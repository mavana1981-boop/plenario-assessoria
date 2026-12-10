"""Resultado da votação nominal.

Quando chega do Infoleg o aviso "Votação nominal encerrada", este módulo procura o resultado na API de
Dados Abertos da Câmara (votações das sessões do dia) e publica um aviso novo, "Resultado da votação
nominal", já com a mensagem padrão de APROVADO/REJEITADO com os votos SIM/NÃO.

O registro da votação na API pode demorar alguns minutos: tenta a cada 20 s por até 15 min.
"""
import json
import logging
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import requests

logger = logging.getLogger(__name__)

_BRT = timezone(timedelta(hours=-3))
API = 'https://dadosabertos.camara.leg.br/api/v2'
_HDR = {'Accept': 'application/json', 'User-Agent': 'PautaPlenario/1.0 (Liderança da Oposição - Câmara dos Deputados)'}
INTERVALO_S = 20
PRAZO_S = 15 * 60
TITULO = 'Resultado da votação nominal'

_get_conn = None
_lock = threading.Lock()
_em_busca = {'ate': 0, 'pendentes': 0, 'desde': None}   # uma busca por vez; cada fim de votação soma 1


def _norm(t):
    t = unicodedata.normalize('NFKD', (t or '').lower())
    return ''.join(ch for ch in t if not unicodedata.combining(ch))


def eh_fim_de_votacao_nominal(titulo, texto):
    t = _norm(f'{titulo or ""} {texto or ""}')
    return bool(re.search(r'votacao nominal encerrad|encerrad[ao] a votacao nominal|'
                          r'encerramento da votacao nominal|votacao encerrad', t))


# ─── Estado: votações já anunciadas ──────────────────────────────────────────
def _ja_anunciadas():
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT valor FROM app_config WHERE chave = ?', ('votacoes_anunciadas',))
        r = c.fetchone()
        return set(json.loads(r[0])) if r and r[0] else set()
    except Exception:
        return set()
    finally:
        conn.close()


def _marcar(vid):
    ja = _ja_anunciadas()
    ja.add(str(vid))
    ja = sorted(ja)[-300:]
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('DELETE FROM app_config WHERE chave = ?', ('votacoes_anunciadas',))
        c.execute('INSERT INTO app_config (chave, valor) VALUES (?, ?)', ('votacoes_anunciadas', json.dumps(ja)))
        conn.commit()
    finally:
        conn.close()


# ─── API ─────────────────────────────────────────────────────────────────────
def _parse_dh(s):
    try:
        return datetime.fromisoformat(str(s)[:19]).replace(tzinfo=_BRT)
    except Exception:
        return None


def votacoes_do_evento(evento_id):
    r = requests.get(f'{API}/votacoes', headers=_HDR, timeout=15,
                     params={'idEvento': evento_id, 'ordem': 'DESC', 'ordenarPor': 'dataHoraRegistro', 'itens': 10})
    r.raise_for_status()
    return r.json().get('dados') or []


def contar_votos(vid):
    """Placar contando os votos individuais (quando a descrição não traz o placar)."""
    r = requests.get(f'{API}/votacoes/{vid}/votos', headers=_HDR, timeout=20)
    r.raise_for_status()
    cont = {'sim': 0, 'nao': 0, 'abs': 0}
    for v in r.json().get('dados') or []:
        t = _norm(v.get('tipoVoto'))
        if t.startswith('sim'):
            cont['sim'] += 1
        elif t.startswith('nao'):
            cont['nao'] += 1
        elif t.startswith('absten'):
            cont['abs'] += 1
    if not (cont['sim'] or cont['nao']):
        return None
    return {k: str(v) if (v or k != 'abs') else '' for k, v in cont.items()}


def _placar(descricao):
    t = _norm(descricao)
    sim = re.search(r'\bsim\s*[:=\-]?\s*(\d{1,3})\b', t)
    nao = re.search(r'\bnao\s*[:=\-]?\s*(\d{1,3})\b', t)
    if not (sim and nao):
        return None
    ab = re.search(r'\babst\w*\s*[:=\-]?\s*(\d{1,3})\b', t)
    return {'sim': sim.group(1), 'nao': nao.group(1), 'abs': ab.group(1) if ab and ab.group(1) != '0' else ''}


# ─── Mensagem ────────────────────────────────────────────────────────────────
def montar_resultado(v, buscar_item=None):
    """(tipo, mensagem, texto_do_aviso) a partir de uma votação da API."""
    from mensagem_aviso import classificar, extrair_proposicoes, montar, LACUNA
    descricao = ' '.join(str(v.get('descricao') or '').split())
    objeto = str(v.get('proposicaoObjeto') or '').strip()
    aprovada = v.get('aprovacao')
    if aprovada is None:
        aprovada = v.get('aprovado')
    placar = _placar(descricao)
    if not placar:
        try:
            placar = contar_votos(v.get('id'))
        except Exception as e:
            logger.warning(f'[resultado] contagem de votos falhou ({v.get("id")}): {e}')
    placar = placar or {'sim': '', 'nao': '', 'abs': ''}
    n = _norm(descricao)
    if aprovada is None:
        aprovada = 1 if re.search(r'\baprovad', n) else (0 if re.search(r'\brejeitad', n) else None)

    # Proposição da mensagem: o objeto da votação (ou o que vier na descrição)
    props = extrair_proposicoes(objeto) or extrair_proposicoes(descricao)
    props = [p for p in props if p[0] != 'REQ'] or props
    item = None
    if props:
        sigla, num, ano = props[0]
        if buscar_item:
            try:
                item = buscar_item(sigla, num, ano, None)
            except Exception:
                item = None
        item = dict(item or {})
        item['projeto'] = f'{sigla} {num}/{ano}'
        # O que foi votado vai na frente: "Substitutivo ao PL 6155/2026", "Emenda Aglutinativa nº 1 ao PL ..."
        m_obj = re.match(r'\s*(?:aprovad[ao]s?|rejeitad[ao]s?)\s+(?:[oa]s?\s+)?'
                         r'(subemenda substitutiva|substitutivo|emenda aglutinativa(?: (?:global|substitutiva))?(?: n[º°o.]*\s*\d+)?'
                         r'|reda[cç][aã]o final|emenda substitutiva(?: global)?(?: n[º°o.]*\s*\d+)?)', descricao, re.I)
        if m_obj and props[0][0] != 'REQ':
            rot = m_obj.group(1).strip()
            rot = rot[0].upper() + rot[1:]
            item['projeto'] = f'{rot} ao {sigla} {num}/{ano}'
    texto_aviso = f'{objeto} — {descricao}' if objeto and objeto not in descricao else descricao

    tipo, extras = classificar('Plenário', descricao)
    if tipo in ('aprovado_nominal', 'rejeitado_nominal', 'aprovado_simbolico'):
        if aprovada in (1, True):
            tipo = 'aprovado_nominal'
        elif aprovada in (0, False) or tipo == 'rejeitado_nominal':
            tipo = 'rejeitado_nominal'
        else:
            tipo = 'aprovado_nominal'
        return tipo, montar(tipo, item, {'votos': placar}), texto_aviso
    if tipo == 'resultado_req':
        extras['votos'] = placar
        extras['resultado'] = 'aprovado_nominal' if aprovada in (1, True) else 'rejeitado_nominal'
        return tipo, montar(tipo, item, extras), texto_aviso

    # Emenda / destaque / outros: mesmo formato, com o objeto votado
    emoji = '✅' if aprovada in (1, True) else '❌'
    res = 'APROVADO' if aprovada in (1, True) else ('REJEITADO' if aprovada in (0, False) else LACUNA)
    frase = re.split(r'[.;]\s', descricao)[0].strip() if descricao else ''
    if not re.match(r'(aprovad|rejeitad|mantid|derrubad)', _norm(frase)):
        frase = f'{frase} — {res}' if frase else res
    proj = f' — *{item["projeto"]}*' if item and item.get('projeto') else ''
    linha_abs = f'\n*Abstenção*: {placar["abs"]} votos' if placar.get('abs') else ''
    msg = (f'{emoji} *{frase}*{proj}'
           f'\n*SIM*: {placar.get("sim") or LACUNA} votos\n*NÃO*: {placar.get("nao") or LACUNA} votos{linha_abs}')
    return ('aprovado_nominal' if aprovada in (1, True) else 'rejeitado_nominal'), msg, texto_aviso


# ─── Busca ───────────────────────────────────────────────────────────────────
def _eventos():
    import monitor_em_analise as mon
    mon._cache_eventos['t'] = 0 if time.time() - mon._cache_eventos.get('t', 0) > 120 else mon._cache_eventos['t']
    return mon._eventos_ativos()


def procurar_uma_vez(desde):
    """Publica o resultado das votações registradas depois de `desde`. Devolve quantas publicou."""
    import avisos_infoleg as av
    publicadas = 0
    ja = _ja_anunciadas()
    buscar = av._buscador(datetime.now(_BRT).strftime('%Y-%m-%d'))
    for ev in _eventos():
        try:
            vots = votacoes_do_evento(ev)
        except Exception as e:
            logger.warning(f'[resultado] votações do evento {ev}: {e}')
            continue
        for v in sorted(vots, key=lambda x: str(x.get('dataHoraRegistro') or '')):
            vid = str(v.get('id') or '')
            dh = _parse_dh(v.get('dataHoraRegistro'))
            if not vid or vid in ja or (dh and dh < desde):
                continue
            try:
                tipo, msg, texto = montar_resultado(v, buscar)
                av.registrar_aviso(TITULO, texto[:600], mensagem_pronta=(tipo, msg))
                publicadas += 1
                logger.info(f'[resultado] votação {vid} publicada ({tipo})')
            except Exception as e:
                logger.warning(f'[resultado] falha ao publicar votação {vid}: {e}')
            _marcar(vid)
            ja.add(vid)
    return publicadas


def _laco():
    try:
        while True:
            with _lock:
                if _em_busca['pendentes'] <= 0 or time.time() > _em_busca['ate']:
                    if _em_busca['pendentes'] > 0:
                        logger.info('[resultado] resultado não apareceu na API dentro do prazo')
                    break
                desde = _em_busca['desde']
            try:
                n = procurar_uma_vez(desde)
                if n:
                    with _lock:
                        _em_busca['pendentes'] -= n
            except Exception as e:
                logger.warning(f'[resultado] ciclo falhou: {e}')
            time.sleep(INTERVALO_S)
    finally:
        with _lock:
            _em_busca.update(ate=0, pendentes=0, desde=None)


def disparar(recebido_em=None):
    """Chamado quando chega "Votação nominal encerrada": procura o resultado em segundo plano."""
    desde = datetime.now(_BRT) - timedelta(minutes=10)
    with _lock:
        rodando = _em_busca['ate'] > time.time()
        _em_busca['pendentes'] += 1
        _em_busca['ate'] = time.time() + PRAZO_S
        if not _em_busca['desde'] or desde < _em_busca['desde']:
            _em_busca['desde'] = desde
        if rodando:
            return
    threading.Thread(target=_laco, daemon=True, name='resultado-votacao').start()


def init(get_conn):
    global _get_conn
    _get_conn = get_conn
