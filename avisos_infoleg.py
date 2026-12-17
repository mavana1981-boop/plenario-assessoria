"""Avisos do Infoleg em tempo real.

Como funciona
-------------
O Infoleg só manda notificação para o próprio aplicativo dele. Um celular Android com o Infoleg logado
roda o MacroDroid (ou Tasker), que lê cada notificação do Infoleg no instante em que ela chega e faz um
POST em /api/infoleg-aviso. Este módulo grava o aviso, mostra na tela /avisos e dispara Web Push para
todos os aparelhos que ativaram as notificações no app.

Chaves
------
- Chave do webhook: variável INFOLEG_CHAVE no Railway; se não existir, é gerada uma vez e guardada no banco
  (aparece para o admin na tela /avisos).
- Chaves VAPID do Web Push: variáveis VAPID_PRIVATE_KEY / VAPID_PUBLIC_KEY (base64url); se não existirem,
  são geradas uma vez e guardadas no banco.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

import requests
from flask import Blueprint, jsonify, render_template, request
from flask_login import current_user, login_required

logger = logging.getLogger(__name__)

avisos_bp = Blueprint('avisos', __name__)

_get_conn = None
_use_pg = False
_ultimo_id = 0            # id do aviso mais recente (só 1 worker no gunicorn → memória é confiável)
_lock = threading.Lock()
_cfg_cache = {}

_BRT = timezone(timedelta(hours=-3))


def _agora():
    return datetime.now(_BRT)


# ─── Banco ───────────────────────────────────────────────────────────────────
def _criar_tabelas():
    conn = _get_conn()
    c = conn.cursor()
    try:
        if _use_pg:
            c.execute('''CREATE TABLE IF NOT EXISTS infoleg_avisos (
                id SERIAL PRIMARY KEY, recebido_em TEXT, titulo TEXT, texto TEXT, hash TEXT)''')
        else:
            c.execute('''CREATE TABLE IF NOT EXISTS infoleg_avisos (
                id INTEGER PRIMARY KEY AUTOINCREMENT, recebido_em TEXT, titulo TEXT, texto TEXT, hash TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS push_inscricoes (
            endpoint TEXT PRIMARY KEY, p256dh TEXT, auth TEXT, username TEXT, criado_em TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS app_config (
            chave TEXT PRIMARY KEY, valor TEXT)''')
        conn.commit()
        # Mensagem gerada no modelo do "Mensagens Plenário" (guardada junto do aviso, no log)
        for col in ('mensagem', 'tipo_msg', 'envio_wa'):
            try:
                if _use_pg:
                    c.execute(f'ALTER TABLE infoleg_avisos ADD COLUMN IF NOT EXISTS {col} TEXT')
                else:
                    c.execute(f'ALTER TABLE infoleg_avisos ADD COLUMN {col} TEXT')
                conn.commit()
            except Exception:
                conn.rollback()
        c.execute('SELECT MAX(id) FROM infoleg_avisos')
        row = c.fetchone()
        global _ultimo_id
        _ultimo_id = int(row[0] or 0) if row else 0
    finally:
        conn.close()


def _cfg(chave, gerar):
    """Lê uma configuração do banco; se não existir, gera com `gerar()` e grava."""
    if chave in _cfg_cache:
        return _cfg_cache[chave]
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT valor FROM app_config WHERE chave = ?', (chave,))
        row = c.fetchone()
        if row and row[0]:
            valor = row[0]
        else:
            valor = gerar()
            if _use_pg:
                c.execute('INSERT INTO app_config (chave, valor) VALUES (?, ?) ON CONFLICT (chave) DO NOTHING',
                          (chave, valor))
            else:
                c.execute('INSERT OR IGNORE INTO app_config (chave, valor) VALUES (?, ?)', (chave, valor))
            conn.commit()
            c.execute('SELECT valor FROM app_config WHERE chave = ?', (chave,))
            valor = c.fetchone()[0]
        _cfg_cache[chave] = valor
        return valor
    finally:
        conn.close()


def chave_webhook():
    return os.environ.get('INFOLEG_CHAVE') or _cfg('infoleg_chave', lambda: secrets.token_urlsafe(24))


def _b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode()


def _chaves_vapid():
    """Retorna (privada_b64url_raw, publica_b64url)."""
    priv = os.environ.get('VAPID_PRIVATE_KEY')
    pub = os.environ.get('VAPID_PUBLIC_KEY')
    if priv and pub:
        return priv, pub

    def gerar():
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization
        k = ec.generate_private_key(ec.SECP256R1())
        raw_priv = k.private_numbers().private_value.to_bytes(32, 'big')
        raw_pub = k.public_key().public_bytes(serialization.Encoding.X962,
                                              serialization.PublicFormat.UncompressedPoint)
        return json.dumps({'priv': _b64url(raw_priv), 'pub': _b64url(raw_pub)})

    d = json.loads(_cfg('vapid', gerar))
    return d['priv'], d['pub']


# ─── Web Push ────────────────────────────────────────────────────────────────
def _enviar_push(titulo, texto, aviso_id):
    try:
        from pywebpush import webpush, WebPushException
        from py_vapid import Vapid
    except ImportError:
        logger.warning('[avisos] pywebpush não instalado — push desativado')
        return
    try:
        priv, _ = _chaves_vapid()
        vapid = Vapid.from_raw(priv.encode())
    except Exception as e:
        logger.error(f'[avisos] chave VAPID inválida: {e}')
        return

    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT endpoint, p256dh, auth FROM push_inscricoes')
        inscricoes = c.fetchall()
    finally:
        conn.close()

    payload = json.dumps({'title': titulo or 'Infoleg', 'body': texto or '',
                          'tag': f'infoleg-{aviso_id}', 'url': '/avisos'}, ensure_ascii=False)
    mortos = []
    enviados = 0
    for endpoint, p256dh, auth in inscricoes:
        try:
            webpush(subscription_info={'endpoint': endpoint, 'keys': {'p256dh': p256dh, 'auth': auth}},
                    data=payload, vapid_private_key=vapid,
                    vapid_claims={'sub': 'mailto:marcelo.uvara@camara.leg.br'},
                    ttl=300, headers={'Urgency': 'high'}, timeout=10)
            enviados += 1
        except WebPushException as e:
            status = getattr(getattr(e, 'response', None), 'status_code', None)
            if status in (404, 410):
                mortos.append(endpoint)
            else:
                logger.warning(f'[avisos] push falhou ({status}): {e}')
        except Exception as e:
            logger.warning(f'[avisos] push falhou: {e}')

    if mortos:
        conn = _get_conn()
        c = conn.cursor()
        try:
            for ep in mortos:
                c.execute('DELETE FROM push_inscricoes WHERE endpoint = ?', (ep,))
            conn.commit()
        finally:
            conn.close()
    logger.info(f'[avisos] push #{aviso_id}: {enviados} enviados, {len(mortos)} inscrições removidas')


# ─── Mensagem no modelo do "Mensagens Plenário" ──────────────────────────────
def _pautas_recentes(data_ref):
    """Pautas guardadas, começando pelas atualizadas no dia do aviso."""
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT evento_id, json_pauta, last_updated FROM pauta_cache_db '
                  'ORDER BY last_updated DESC LIMIT 20')
        rows = c.fetchall()
    finally:
        conn.close()
    rows = sorted(rows, key=lambda r: (str(r[2] or '')[:10] != data_ref, ))
    out = []
    for ev, js, _ in rows:
        try:
            out.append((ev, json.loads(js or '[]')))
        except Exception:
            continue
    return out


def _dados_item(evento_id, item, projeto):
    id_p = str(item.get('id_principal') or '')
    resumo = orientacao = ''
    conn = _get_conn()
    c = conn.cursor()
    try:
        try:
            c.execute('SELECT resumo FROM resumos_ia WHERE evento_id = ? AND id_proposicao = ?', (evento_id, id_p))
            r = c.fetchone()
            resumo = (r[0] or '').strip() if r else ''
        except Exception:
            conn.rollback()
        try:
            c.execute('SELECT orientacao FROM notas WHERE item_key = ?', (f'PROP_{id_p}',))
            r = c.fetchone()
            orientacao = (r[0] or '').strip() if r else ''
        except Exception:
            conn.rollback()
    finally:
        conn.close()
    return {'projeto': projeto, 'id_principal': id_p, 'ementa': item.get('ementa') or '', 'autor': item.get('autor') or '',
            'relator': item.get('relator') or '', 'orientacao': orientacao or item.get('orientacao') or '',
            'resumo': resumo}


def _buscador(data_ref):
    from mensagem_aviso import extrair_proposicoes
    pautas = None

    def buscar(sigla, num, ano, ordem):
        nonlocal pautas
        if pautas is None:
            pautas = _pautas_recentes(data_ref)
        if ordem:
            # "Item N" só é confiável na pauta do próprio dia
            for ev, itens in pautas[:1]:
                for it in itens:
                    if str(it.get('ordem')) == str(ordem):
                        orig = (it.get('projeto_original') or it.get('projeto') or '').split(' ao ')[0].strip()
                        return _dados_item(ev, it, orig)
            return None
        rotulo = f'{sigla} {num}/{ano}'
        parcial = None
        for ev, itens in pautas:
            for it in itens:
                orig = (it.get('projeto_original') or '').split(' ao ')[0]
                ref = (it.get('projeto') or '').split(' ao ')[1] if ' ao ' in (it.get('projeto') or '') else ''
                for codigos, eh_ref in ((extrair_proposicoes(orig), False), (extrair_proposicoes(ref), True)):
                    for s2, n2, a2 in codigos:
                        if (n2, a2) != (num, ano):
                            continue
                        if s2 == sigla and not eh_ref:
                            return _dados_item(ev, it, rotulo)
                        if parcial is None:
                            parcial = (ev, it)
        if parcial:
            return _dados_item(parcial[0], parcial[1], rotulo)
        return None
    return buscar


_cache_dtq = {}


def destaques_da_proposicao(id_proposicao):
    """Destaques (DTQ) da matéria na página de destaques do Plenário — número, autoria e descrição.
    Guarda por 2 min para não repetir a busca a cada aviso."""
    import html as ihtml
    id_p = str(id_proposicao or '')
    if not id_p:
        return []
    agora = time.time()
    if id_p in _cache_dtq and agora - _cache_dtq[id_p][0] < 120:
        return _cache_dtq[id_p][1]

    def limpo(t):
        return re.sub(r'\s+', ' ', ihtml.unescape(re.sub(r'<[^>]+>', '', t or ''))).strip()
    out = []
    try:
        r = requests.get('https://www.camara.leg.br/pplen/destaques.html',
                         params={'codOrgao': 180, 'codProposicao': id_p}, timeout=10)
        r.raise_for_status()
        for row in re.findall(r'<tr[^>]*>(.*?)</tr>', r.text, flags=re.S | re.I):
            cols = re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row, flags=re.S | re.I)
            if len(cols) < 3 or 'DTQ' not in limpo(cols[0]).upper():
                continue
            out.append({'numero': limpo(cols[0]), 'autoria': limpo(cols[1]), 'descricao': limpo(cols[2])})
    except Exception as e:
        logger.warning(f'[avisos] destaques da proposição {id_p}: {e}')
        return _cache_dtq.get(id_p, (0, []))[1]
    _cache_dtq[id_p] = (agora, out)
    return out


def _prop_em_votacao(recebido_em=None):
    """Matérias candidatas a "a matéria em votação", da mais provável para a menos: as citadas nos avisos
    do dia (mais recente primeiro) e depois as da pauta do dia. Usada quando o aviso de votação nominal
    de um DTQ não diz de qual matéria é — cada candidata só vale se o DTQ existir nela."""
    from mensagem_aviso import extrair_proposicoes
    ate = recebido_em if recebido_em and len(recebido_em) > 10 else _agora().strftime('%Y-%m-%d %H:%M:%S')
    dia = ate[:10]
    out = []
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT texto FROM infoleg_avisos WHERE recebido_em <= ? AND recebido_em >= ? '
                  'ORDER BY recebido_em DESC, id DESC LIMIT 40', (ate, dia))
        for (txt,) in c.fetchall():
            for p in extrair_proposicoes(txt or ''):
                if p[0] != 'REQ' and p not in out:
                    out.append(p)
    except Exception as e:
        logger.warning(f'[avisos] matéria em votação: {e}')
    finally:
        conn.close()
    try:
        for _, itens in _pautas_recentes(dia)[:1]:
            for it in itens:
                orig = (it.get('projeto_original') or it.get('projeto') or '').split(' ao ')[0]
                for p in extrair_proposicoes(orig)[:1]:
                    if p not in out:
                        out.append(p)
    except Exception as e:
        logger.warning(f'[avisos] pauta para matéria em votação: {e}')
    return out or None


def gerar_mensagem_aviso(titulo, texto, recebido_em=None):
    """(tipo, mensagem) — nunca levanta exceção (um aviso não pode se perder por causa da mensagem)."""
    try:
        from mensagem_aviso import gerar_mensagem
        data_ref = (recebido_em or _agora().strftime('%Y-%m-%d'))[:10]
        return gerar_mensagem(titulo, texto, _buscador(data_ref), destaques_da_proposicao,
                              prop_padrao=_prop_em_votacao(recebido_em))
    except Exception as e:
        logger.warning(f'[avisos] não gerou mensagem: {e}')
        return None, ''


TITULO_EM_ANALISE = 'Em análise no Plenário'


def _mensagem_para(titulo, texto, recebido_em):
    """Avisos do monitor de "Propostas em análise" são sempre Apresentação; os demais vêm do texto."""
    if titulo == TITULO_EM_ANALISE:
        try:
            from mensagem_aviso import extrair_proposicoes, montar
            props = extrair_proposicoes(texto)
            if props:
                sigla, num, ano = props[0]
                item = _buscador((recebido_em or '')[:10] or _agora().strftime('%Y-%m-%d'))(sigla, num, ano, None) or {}
                item = dict(item)
                item['projeto'] = f'{sigla} {num}/{ano}'
                if not item.get('ementa') and ' — ' in (texto or ''):
                    item['ementa'] = texto.split(' — ', 1)[1]
                return 'apresentacao', montar('apresentacao', item, {})
        except Exception as e:
            logger.warning(f'[avisos] mensagem de em-análise: {e}')
    if titulo in ('Resultado da votação nominal', 'Resultado da votação simbólica'):
        try:
            import resultado_votacao as rv
            tipo, msg, _ = rv.montar_resultado(rv.v_do_texto(texto),
                                               _buscador((recebido_em or '')[:10] or _agora().strftime('%Y-%m-%d')),
                                               nominal=(titulo == rv.TITULO),
                                               prop_padrao=rv.prop_anterior(recebido_em or _agora().strftime('%Y-%m-%d %H:%M:%S')))
            return tipo, msg
        except Exception as e:
            logger.warning(f'[avisos] mensagem de resultado: {e}')
    return gerar_mensagem_aviso(titulo, texto, recebido_em)


def _gravar_mensagem(aviso_id, tipo, mensagem):
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('UPDATE infoleg_avisos SET mensagem = ?, tipo_msg = ? WHERE id = ?',
                  (mensagem or '', tipo or '', aviso_id))
        conn.commit()
    finally:
        conn.close()


def _preencher_antigos():
    """Gera a mensagem dos avisos que chegaram antes desta função existir."""
    try:
        conn = _get_conn()
        c = conn.cursor()
        try:
            from mensagem_aviso import VERSAO
            c.execute('SELECT valor FROM app_config WHERE chave = ?', ('msg_aviso_versao',))
            r = c.fetchone()
            refazer_todos = not r or r[0] != VERSAO
            filtro = '' if refazer_todos else 'WHERE mensagem IS NULL '
            c.execute('SELECT id, recebido_em, titulo, texto FROM infoleg_avisos ' + filtro +
                      'ORDER BY id DESC LIMIT 500')
            rows = c.fetchall()
            if refazer_todos:
                c.execute('DELETE FROM app_config WHERE chave = ?', ('msg_aviso_versao',))
                c.execute('INSERT INTO app_config (chave, valor) VALUES (?, ?)', ('msg_aviso_versao', VERSAO))
                conn.commit()
        finally:
            conn.close()
        for aid, rec, tit, txt in rows:
            tipo, msg = _mensagem_para(tit, txt, rec)
            _gravar_mensagem(aid, tipo, msg)
        if rows:
            logger.info(f'[avisos] mensagens geradas para {len(rows)} avisos antigos')
    except Exception as e:
        logger.warning(f'[avisos] preenchimento de mensagens antigas falhou: {e}')


# ─── Recebimento ─────────────────────────────────────────────────────────────
def _ler_campos():
    """Aceita query string, formulário, JSON ou texto puro — o MacroDroid pode mandar de vários jeitos."""
    titulo = request.values.get('titulo') or request.values.get('title') or ''
    texto = request.values.get('texto') or request.values.get('text') or ''
    if not (titulo or texto):
        dados = request.get_json(silent=True, force=True)
        if isinstance(dados, dict):
            titulo = str(dados.get('titulo') or dados.get('title') or '')
            texto = str(dados.get('texto') or dados.get('text') or '')
        elif request.data:
            texto = request.data.decode('utf-8', 'replace')
    # Campos extras (ex.: texto grande, subtexto, ticker da notificação): junta os que vierem preenchidos.
    # Assim dá para mandar vários "textos mágicos" do MacroDroid sem precisar mexer no app.
    partes = [texto.strip()] if texto.strip() else []
    for k in request.values.keys():
        if k.lower() in ('chave', 'titulo', 'title', 'texto', 'text'):
            continue
        for v in request.values.getlist(k):
            v = (v or '').strip()
            if v and v != titulo.strip() and not v.startswith('{') and all(v not in p for p in partes):
                partes = [p for p in partes if p not in v]  # se o novo contém um anterior, fica só o maior
                partes.append(v)
    if not titulo.strip() and len(partes) > 1:
        titulo = partes.pop(0)
    texto = '\n'.join(partes)
    return titulo.strip()[:300], texto.strip()[:4000]


def registrar_aviso(titulo, texto, mensagem_pronta=None, deduplicar=True):
    """Grava o aviso (ignorando repetição do mesmo texto em 2 min) e dispara o push. Retorna id ou None.

    `mensagem_pronta` = (tipo, mensagem) quando quem chama já montou a mensagem (ex.: monitor de
    "Propostas em análise"); senão ela é gerada a partir do texto do aviso."""
    global _ultimo_id
    h = hashlib.sha1(f'{titulo}\n{texto}'.encode()).hexdigest()
    agora = _agora()
    if mensagem_pronta:
        tipo_msg, mensagem = mensagem_pronta
    else:
        tipo_msg, mensagem = gerar_mensagem_aviso(titulo, texto, agora.strftime('%Y-%m-%d'))
    limite = (agora - timedelta(minutes=2)).strftime('%Y-%m-%d %H:%M:%S')
    with _lock:
        conn = _get_conn()
        c = conn.cursor()
        try:
            if deduplicar:
                c.execute('SELECT id FROM infoleg_avisos WHERE hash = ? AND recebido_em >= ?', (h, limite))
                if c.fetchone():
                    return None
            valores = (agora.strftime('%Y-%m-%d %H:%M:%S'), titulo, texto, h, mensagem or '', tipo_msg or '')
            sql = ('INSERT INTO infoleg_avisos (recebido_em, titulo, texto, hash, mensagem, tipo_msg) '
                   'VALUES (?, ?, ?, ?, ?, ?)')
            if _use_pg:
                c.execute(sql + ' RETURNING id', valores)
                novo_id = c.fetchone()[0]
            else:
                c.execute(sql, valores)
                novo_id = c.lastrowid
            conn.commit()
        finally:
            conn.close()
        _ultimo_id = max(_ultimo_id, int(novo_id))
    threading.Thread(target=_enviar_push, args=(titulo, texto, novo_id), daemon=True).start()
    try:
        import resultado_votacao
        if titulo not in resultado_votacao.TITULOS and resultado_votacao.eh_fim_de_votacao_nominal(titulo, texto):
            resultado_votacao.disparar()
    except Exception as e:
        logger.warning(f'[avisos] busca do resultado da votação não disparou: {e}')
    try:
        import whatsapp_envio
        whatsapp_envio.enviar_aviso(novo_id, mensagem)
    except Exception as e:
        logger.warning(f'[avisos] envio ao WhatsApp não disparou: {e}')
    return novo_id


@avisos_bp.route('/api/infoleg-aviso', methods=['POST', 'GET'])
def receber_aviso():
    chave = request.values.get('chave') or request.headers.get('X-Chave') or ''
    if not hmac.compare_digest(chave, chave_webhook()):
        return jsonify({'ok': False, 'erro': 'chave inválida'}), 403
    titulo, texto = _ler_campos()
    logger.info(f'[avisos] recebido: campos={[k for k in request.values.keys() if k != "chave"]} '
                f'titulo={len(titulo)}c texto={len(texto)}c corpo={len(request.data or b"")}b')
    if not (titulo or texto):
        # Chega vazio quando a ação é testada à mão no MacroDroid (sem notificação real, o texto mágico fica vazio).
        # Registra mesmo assim, para confirmar que a ligação celular → app está funcionando.
        logger.info(f'[avisos] aviso vazio recebido ({request.method}, {request.content_type})')
        titulo, texto = 'Conexão com o celular OK', '(chegou sem texto — normal ao testar a ação à mão no MacroDroid)'
    novo_id = registrar_aviso(titulo, texto)
    return jsonify({'ok': True, 'id': novo_id, 'duplicado': novo_id is None})


# ─── Consulta e tela ─────────────────────────────────────────────────────────
@avisos_bp.route('/api/avisos')
@login_required
def listar_avisos():
    try:
        apos = int(request.args.get('apos', 0))
    except ValueError:
        apos = 0
    # Atalho barato para o polling: nada novo → nem abre conexão
    if apos >= _ultimo_id:
        return jsonify({'ultimo_id': _ultimo_id, 'avisos': []})
    limite = min(int(request.args.get('limite', 100) or 100), 300)
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT id, recebido_em, titulo, texto, mensagem, tipo_msg, envio_wa FROM infoleg_avisos WHERE id > ? '
                  'ORDER BY id DESC LIMIT ?', (apos, limite))
        from mensagem_aviso import ROTULOS
        avisos = [{'id': r[0], 'recebido_em': r[1], 'titulo': r[2] or '', 'texto': r[3] or '',
                   'mensagem': r[4] or '', 'tipo_msg': ROTULOS.get(r[5] or '', ''), 'envio_wa': r[6] or ''}
                  for r in c.fetchall()]
        if not pode_whatsapp():
            for a in avisos:
                a.pop('envio_wa', None)
    finally:
        conn.close()
    return jsonify({'ultimo_id': _ultimo_id, 'avisos': avisos})


@avisos_bp.route('/avisos')
@login_required
def tela_avisos():
    eh_admin = (current_user.role or '').lower() == 'admin'
    webhook = ''
    if eh_admin:
        base = request.url_root.rstrip('/').replace('http://', 'https://')
        webhook = f'{base}/api/infoleg-aviso?chave={chave_webhook()}'
    return render_template('avisos.html', eh_admin=eh_admin, webhook=webhook, pode_wa=pode_whatsapp(),
                           popup=bool(request.args.get('popup')))


@avisos_bp.route('/api/avisos/em-analise/agora', methods=['POST'])
@login_required
def em_analise_agora():
    """Botão de atualizar: busca já, na página da sessão, a matéria em análise e cria o aviso se for nova."""
    import monitor_em_analise as mon
    try:
        res = mon.verificar_agora()
    except Exception as e:
        return jsonify({'ok': False, 'erro': str(e)}), 500
    return jsonify({'ok': True, 'sessoes': res})


@avisos_bp.route('/api/avisos/resultado/agora', methods=['POST'])
@login_required
def resultado_agora():
    """Botão: procura já, na API, o resultado das votações da última hora ainda não publicadas."""
    import resultado_votacao as rv
    try:
        n = rv.procurar_uma_vez(_agora() - timedelta(minutes=60))
    except Exception as e:
        return jsonify({'ok': False, 'erro': str(e)}), 500
    return jsonify({'ok': True, 'publicadas': n})


@avisos_bp.route('/api/avisos/teste', methods=['POST'])
@login_required
def aviso_teste():
    if (current_user.role or '').lower() != 'admin':
        return jsonify({'ok': False}), 403
    novo_id = registrar_aviso('Teste — Pauta Plenário',
                              f'Aviso de teste enviado às {_agora().strftime("%H:%M:%S")}')
    return jsonify({'ok': True, 'id': novo_id})


@avisos_bp.route('/api/avisos/<int:aviso_id>/mensagem', methods=['POST'])
@login_required
def regerar_mensagem(aviso_id):
    """Refaz a mensagem de um aviso (ex.: a pauta ou a orientação foram preenchidas depois)."""
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT recebido_em, titulo, texto FROM infoleg_avisos WHERE id = ?', (aviso_id,))
        row = c.fetchone()
    finally:
        conn.close()
    if not row:
        return jsonify({'ok': False, 'erro': 'aviso não encontrado'}), 404
    row = list(row)
    try:
        import resultado_votacao as rv
        if row[1] in rv.TITULOS:   # resultado de requerimento sem dizer qual: tenta identificar agora
            novo = rv.completar_texto_req(aviso_id)
            if novo:
                row[2] = novo
                conn = _get_conn()
                c = conn.cursor()
                try:
                    c.execute('UPDATE infoleg_avisos SET texto = ? WHERE id = ?', (novo, aviso_id))
                    conn.commit()
                finally:
                    conn.close()
    except Exception as e:
        logger.warning(f'[avisos] identificação do requerimento do aviso {aviso_id}: {e}')
    tipo, msg = _mensagem_para(row[1], row[2], row[0])
    _gravar_mensagem(aviso_id, tipo, msg)
    from mensagem_aviso import ROTULOS
    return jsonify({'ok': True, 'mensagem': msg, 'tipo_msg': ROTULOS.get(tipo or '', '')})


@avisos_bp.route('/api/avisos/em-analise')
@login_required
def diagnostico_em_analise():
    """Diagnóstico do monitor de "Propostas em análise". ?evento=ID lê a página do evento agora."""
    import monitor_em_analise as mon
    ev = request.args.get('evento')
    out = {'ultimas_leituras': mon.estado()}
    if ev:
        try:
            itens = mon.ler_evento(ev)
            out['evento'] = ev
            out['em_analise'] = itens
            out['mensagens'] = [mon.montar_mensagem(ev, it) for it in itens]
        except Exception as e:
            out['erro'] = str(e)
    return jsonify(out)


# ─── WhatsApp (WAHA) ─────────────────────────────────────────────────────────
def _eh_admin():
    return (current_user.role or '').lower() == 'admin'


def pode_whatsapp():
    """Só os usuários de WA_USUARIOS (padrão: marcelo.uvara) veem e mexem no envio aos grupos."""
    permitidos = {u.strip().lower() for u in (os.environ.get('WA_USUARIOS') or 'marcelo.uvara').split(',') if u.strip()}
    return (getattr(current_user, 'username', '') or '').strip().lower() in permitidos


@avisos_bp.route('/api/whatsapp/status')
@login_required
def whatsapp_status():
    if not pode_whatsapp():
        return jsonify({'ok': False, 'configurado': False}), 403
    import whatsapp_envio as wa
    out = {'configurado': wa.configurado(), 'ativo': wa.ativo()}
    if wa.configurado():
        out['sessao'] = wa.status_sessao()
        if request.args.get('grupos'):
            try:
                wa.resolver_grupos(forcar=True)
                out['destinos'] = wa._grupos_cache['nomes']
                out['todos_grupos'] = [g['nome'] + (' (comunidade)' if g['comunidade'] else '')
                                       + (' (avisos)' if g['avisos'] else '') for g in wa.listar_grupos()]
            except Exception as e:
                out['erro_grupos'] = str(e)
        else:
            out['destinos'] = wa._grupos_cache['nomes']
    return jsonify(out)


@avisos_bp.route('/api/avisos/envio-wa')
@login_required
def status_envio_wa():
    if not pode_whatsapp():
        return jsonify({'ok': False, 'configurado': False}), 403
    ids = [int(x) for x in (request.args.get('ids') or '').split(',') if x.strip().isdigit()][:50]
    if not ids:
        return jsonify({})
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute(f'SELECT id, envio_wa FROM infoleg_avisos WHERE id IN ({",".join("?" * len(ids))})', ids)
        return jsonify({str(r[0]): r[1] or '' for r in c.fetchall()})
    finally:
        conn.close()


@avisos_bp.route('/api/whatsapp/conectar', methods=['POST'])
@login_required
def whatsapp_conectar():
    if not pode_whatsapp():
        return jsonify({'ok': False, 'configurado': False}), 403
    import whatsapp_envio as wa
    return jsonify({'ok': True, 'sessao': wa.garantir_sessao()})


@avisos_bp.route('/api/whatsapp/qr.png')
@login_required
def whatsapp_qr():
    if not pode_whatsapp():
        return jsonify({'ok': False, 'configurado': False}), 403
    import whatsapp_envio as wa
    from flask import Response
    try:
        return Response(wa.qr_png(), mimetype='image/png', headers={'Cache-Control': 'no-store'})
    except Exception as e:
        return jsonify({'erro': str(e)}), 502


@avisos_bp.route('/api/whatsapp/ativo', methods=['POST'])
@login_required
def whatsapp_ativo():
    if not pode_whatsapp():
        return jsonify({'ok': False, 'configurado': False}), 403
    import whatsapp_envio as wa
    lig = bool((request.get_json(silent=True) or {}).get('ativo'))
    wa.definir_ativo(lig)
    return jsonify({'ok': True, 'ativo': lig})


@avisos_bp.route('/api/avisos/<int:aviso_id>/enviar-wa', methods=['POST'])
@login_required
def enviar_wa_manual(aviso_id):
    if not pode_whatsapp():
        return jsonify({'ok': False, 'configurado': False}), 403
    """Envia a mensagem de um aviso aos grupos agora (ex.: depois de completar com o 'refazer')."""
    import whatsapp_envio as wa
    if not wa.configurado():
        return jsonify({'ok': False, 'erro': 'WhatsApp não configurado'}), 400
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT mensagem FROM infoleg_avisos WHERE id = ?', (aviso_id,))
        row = c.fetchone()
    finally:
        conn.close()
    msg = (row[0] or '') if row else ''
    if not wa.pode_enviar(msg):
        return jsonify({'ok': False, 'erro': 'A mensagem tem campos em branco (_____). Complete antes de enviar.'}), 400
    wa._registrar(aviso_id, 'enviando…')
    threading.Thread(target=wa._enviar, args=(aviso_id, msg, True), daemon=True).start()
    return jsonify({'ok': True})


# ─── Inscrição de aparelhos para Web Push ────────────────────────────────────
@avisos_bp.route('/api/push/chave')
@login_required
def push_chave():
    return jsonify({'publica': _chaves_vapid()[1]})


@avisos_bp.route('/api/push/inscrever', methods=['POST'])
@login_required
def push_inscrever():
    d = request.get_json(silent=True) or {}
    endpoint = d.get('endpoint')
    keys = d.get('keys') or {}
    if not (endpoint and keys.get('p256dh') and keys.get('auth')):
        return jsonify({'ok': False, 'erro': 'inscrição incompleta'}), 400
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('DELETE FROM push_inscricoes WHERE endpoint = ?', (endpoint,))
        c.execute('INSERT INTO push_inscricoes (endpoint, p256dh, auth, username, criado_em) VALUES (?, ?, ?, ?, ?)',
                  (endpoint, keys['p256dh'], keys['auth'], current_user.username,
                   _agora().strftime('%Y-%m-%d %H:%M:%S')))
        conn.commit()
    finally:
        conn.close()
    return jsonify({'ok': True})


@avisos_bp.route('/api/push/cancelar', methods=['POST'])
@login_required
def push_cancelar():
    endpoint = (request.get_json(silent=True) or {}).get('endpoint')
    if endpoint:
        conn = _get_conn()
        c = conn.cursor()
        try:
            c.execute('DELETE FROM push_inscricoes WHERE endpoint = ?', (endpoint,))
            conn.commit()
        finally:
            conn.close()
    return jsonify({'ok': True})


def init_avisos(app, get_conn, use_postgres):
    global _get_conn, _use_pg
    _get_conn = get_conn
    _use_pg = use_postgres
    try:
        _criar_tabelas()
        import whatsapp_envio
        whatsapp_envio.init(get_conn)
        import resultado_votacao
        resultado_votacao.init(get_conn)
        def _correcoes():
            resultado_votacao.corrigir_antigos()
            resultado_votacao.completar_destaques_0912()
            resultado_votacao.completar_destaques_recentes()
            resultado_votacao.completar_requerimentos_recentes()
        threading.Thread(target=_correcoes, daemon=True).start()
        logger.info('✅ Avisos do Infoleg prontos')
        threading.Thread(target=_preencher_antigos, daemon=True).start()
    except Exception as e:
        logger.error(f'❌ Avisos do Infoleg: erro ao criar tabelas: {e}')
    app.register_blueprint(avisos_bp)
