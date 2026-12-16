"""Resultado das votações do Plenário (nominal ou simbólica).

Quando chega do Infoleg o aviso "Votação nominal encerrada", este módulo procura o resultado na API de
Dados Abertos da Câmara (votações das sessões do dia) e publica um aviso novo, "Resultado da votação
nominal", já com a mensagem padrão de APROVADO/REJEITADO com os votos SIM/NÃO.

O registro da votação na API pode demorar alguns minutos: tenta a cada 20 s por até 15 min.

Nominal x simbólica: a API lista as duas. Uma votação só é tratada como NOMINAL se foi anunciada antes
por aviso do Infoleg ("votação nominal..." / "Votação nominal encerrada") — cada anúncio vale para uma
votação só — ou se a própria API traz o placar (Sim/Não). Sem isso, foi votação SIMBÓLICA: sai como
"Resultado da votação simbólica", sem linhas de SIM/NÃO.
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
TITULO_SIMB = 'Resultado da votação simbólica'
TITULOS = (TITULO, TITULO_SIMB)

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


# ─── Anúncios de votação nominal (avisos do Infoleg) ─────────────────────────
_RE_INICIO_NOMINAL = r'votacao nominal|processo nominal|votacao no painel|painel de votacao'
JANELA_INICIO_S = 40 * 60   # início anunciado até 40 min antes do registro da votação
JANELA_FIM_S = 15 * 60      # "encerrada" até 15 min antes/depois do registro


def _usados():
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT valor FROM app_config WHERE chave = ?', ('anuncios_nominais_usados',))
        r = c.fetchone()
        return set(int(x) for x in json.loads(r[0])) if r and r[0] else set()
    except Exception:
        return set()
    finally:
        conn.close()


def _gravar_usados(usados):
    lista = sorted(usados)[-500:]
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('DELETE FROM app_config WHERE chave = ?', ('anuncios_nominais_usados',))
        c.execute('INSERT INTO app_config (chave, valor) VALUES (?, ?)', ('anuncios_nominais_usados', json.dumps(lista)))
        conn.commit()
    finally:
        conn.close()


def anuncios_nominais(desde):
    """Avisos do Infoleg recebidos desde `desde` que anunciam votação nominal: [{id, dh, fim}]."""
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT id, recebido_em, titulo, texto FROM infoleg_avisos WHERE recebido_em >= ? ORDER BY id',
                  (desde.strftime('%Y-%m-%d %H:%M:%S'),))
        rows = c.fetchall()
    except Exception:
        rows = []
    finally:
        conn.close()
    out = []
    for aid, rec, tit, txt in rows:
        if tit in TITULOS or tit == 'Em análise no Plenário':
            continue
        dh = _parse_dh(str(rec).replace(' ', 'T'))
        if not dh:
            continue
        fim = eh_fim_de_votacao_nominal(tit, txt)
        if fim or re.search(_RE_INICIO_NOMINAL, _norm(f'{tit or ""} {txt or ""}')):
            out.append({'id': int(aid), 'dh': dh, 'fim': fim})
    return out


def reivindicar_anuncio(dh, anuncios, usados):
    """Há anúncio de votação nominal (ainda não usado) para a votação registrada em `dh`? Se houver, marca
    como usado o anúncio e o seu par (início ↔ encerrada da mesma votação) e devolve True."""
    if not dh:
        return False
    cands = []
    for a in anuncios:
        if a['id'] in usados:
            continue
        d = (a['dh'] - dh).total_seconds()
        if a['fim'] and -JANELA_FIM_S <= d <= JANELA_FIM_S:
            cands.append((0, abs(d), a))
        elif not a['fim'] and -JANELA_INICIO_S <= d <= 5 * 60:
            # Início seguido de "encerrada" bem antes desta votação: era de outra votação, já terminada.
            if any(b['fim'] and a['dh'] <= b['dh'] < dh - timedelta(seconds=JANELA_FIM_S) for b in anuncios):
                continue
            cands.append((1, abs(d), a))
    if not cands:
        return False
    a = min(cands, key=lambda x: (x[0], x[1]))[2]
    usados.add(a['id'])
    # Par da mesma votação: o "encerrada" logo depois do início (ou o início logo antes do "encerrada"),
    # sem outro anúncio do mesmo tipo no meio.
    if a['fim']:
        antes = [b for b in anuncios if b['dh'] <= a['dh'] and b['id'] != a['id']
                 and (a['dh'] - b['dh']).total_seconds() <= JANELA_INICIO_S]
        antes.sort(key=lambda b: b['dh'], reverse=True)
        for b in antes:
            if b['fim']:
                break
            if b['id'] not in usados:
                usados.add(b['id'])
                break
    else:
        depois = [b for b in anuncios if b['dh'] >= a['dh'] and b['id'] != a['id']
                  and (b['dh'] - a['dh']).total_seconds() <= JANELA_INICIO_S]
        depois.sort(key=lambda b: b['dh'])
        for b in depois:
            if not b['fim']:
                break
            if b['id'] not in usados:
                usados.add(b['id'])
                break
    return True


# ─── API ─────────────────────────────────────────────────────────────────────
def _parse_dh(s):
    try:
        return datetime.fromisoformat(str(s)[:19]).replace(tzinfo=_BRT)
    except Exception:
        return None


def votacoes_do_evento(evento_id):
    r = requests.get(f'{API}/votacoes', headers=_HDR, timeout=15,
                     params={'idEvento': evento_id, 'ordem': 'DESC', 'ordenarPor': 'dataHoraRegistro', 'itens': 50})
    r.raise_for_status()
    return r.json().get('dados') or []


def detalhe_votacao(vid):
    """Detalhe da votação: traz "descUltimaAberturaVotacao" (ex.: "Votação do DTQ 4 (PL): Destaque para Votação
    em Separado do artigo 35 ...") e "proposicoesAfetadas"."""
    r = requests.get(f'{API}/votacoes/{vid}', headers=_HDR, timeout=20)
    r.raise_for_status()
    return r.json().get('dados') or {}


def _completar(v):
    """Junta à votação da lista os campos do detalhe (abertura da votação e proposição afetada)."""
    if v.get('descUltimaAberturaVotacao') is not None or not v.get('id'):
        return v
    try:
        d = detalhe_votacao(v['id'])
        for k in ('descUltimaAberturaVotacao', 'proposicoesAfetadas'):
            if d.get(k) and not v.get(k):
                v[k] = d[k]
        if v.get('aprovacao') is None and d.get('aprovacao') is not None:
            v['aprovacao'] = d['aprovacao']
    except Exception as e:
        logger.warning(f'[resultado] detalhe da votação {v.get("id")}: {e}')
    return v


def destaque(abertura):
    """("4", "PL", "DVS do artigo 35 do substitutivo") a partir da abertura da votação; None se não for destaque."""
    a = ' '.join(str(abertura or '').split())
    m = re.search(r'\b(?:DTQ|DVS|Destaque)\s*(?:n[º°o.]*\s*)?(\d+)\s*(?:\(([^)]*)\))?\s*:?\s*(.*)', a, re.I)
    if not m:
        return None
    num, partido, obj = m.group(1), (m.group(2) or '').strip(), m.group(3)
    partido = re.sub(r'^Fdr\.?\s*', 'Federação ', partido)
    obj = re.sub(r'\s*\(\d+\s*,\s*[IVX]+\)\.?\s*$', '', obj)           # "(161, I)"
    obj = re.sub(r',?\s*(?:apresentad[oa]|oferecid[oa])\s+(?:ao|à|a)\s+\S+\s+\d+/\d+\.?$', '', obj, flags=re.I)
    obj = re.sub(r',\s*do\s+(substitutivo)\s*$', r' do \1', obj, flags=re.I)
    obj = re.sub(r'^destaque para vota[cç][aã]o em separado\s+', 'DVS ', obj, flags=re.I)
    obj = re.sub(r'^destaque (?:de|da|do)\s+', '', obj, flags=re.I)
    obj = obj.strip(' .,')
    return num, partido, obj


def v_do_texto(texto):
    """Reconstrói a votação a partir do texto gravado no aviso ("objeto — descrição [abertura]")."""
    texto = texto or ''
    req = None
    m = _RE_MARCA_REQ.search(texto)
    if m:
        req, texto = {'tipo': m.group(1).strip(), 'autor': m.group(2).strip()}, texto[:m.start()]
    abertura = ''
    m = re.search(r'\s*\[(Vota[cç][aã]o d[oa][^\[\]]*)\]?\s*$', texto)
    if m:
        abertura, texto = m.group(1), texto[:m.start()]
    desc = texto.split(' — ', 1)[1] if ' — ' in texto and not _norm(texto).startswith(('aprovad', 'rejeitad', 'mantid')) else texto
    obj = texto.split(' — ')[0] if desc != texto else ''
    v = {'descricao': desc, 'proposicaoObjeto': obj, 'descUltimaAberturaVotacao': abertura}
    if req:
        v['_req'] = req
    return v


# Qual requerimento foi votado (tipo | autor), gravado no fim do texto do aviso: " {Req: Retirada de Pauta | Dep. X (PT/SC)}"
_RE_MARCA_REQ = re.compile(r'\s*\{Req:\s*([^|{}]*?)\s*\|\s*([^{}]*)\}\s*$')


def marca_req(req):
    return f' {{Req: {req.get("tipo") or ""} | {req.get("autor") or ""}}}' if req and req.get('tipo') else ''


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


LIMITE_TEXTO = 600


def cortar_texto(texto, limite=LIMITE_TEXTO):
    """Corta o texto do aviso sem perder a abertura da votação "[Votação do DTQ 4 (PL): ...]" do fim —
    é dela que saem o número e o partido do destaque quando a mensagem é refeita."""
    texto = texto or ''
    if len(texto) <= limite:
        return texto
    m = _RE_MARCA_REQ.search(texto)
    if m:
        marca = texto[m.start():].strip()
        return cortar_texto(texto[:m.start()], limite - len(marca) - 1) + ' ' + marca
    m = re.search(r'\s*\[(Vota[cç][aã]o d[oa][^\[\]]*)\]\s*$', texto)
    if not m:
        return texto[:limite]
    abertura = m.group(1)
    if len(abertura) > limite // 2:
        abertura = abertura[:limite // 2].rstrip()
    sufixo = f' [{abertura}]'
    return texto[:m.start()][:limite - len(sufixo)].rstrip() + sufixo


# ─── Mensagem ────────────────────────────────────────────────────────────────
def _frase(descricao, aprovada, dtq=None):
    """(frase, aprovada, linha_extra) do objeto votado. Destaque (DVS/DTQ): "Mantido o texto" = destaque
    rejeitado. `dtq` = (número, partido, objeto) da abertura da votação, quando é destaque."""
    from mensagem_aviso import LACUNA
    n = _norm(descricao)
    nome = 'Destaque'
    extra = ''
    if dtq:
        num, partido, obj = dtq
        nome = f'Destaque nº {num}' + (f' ({partido})' if partido else '')
    if re.match(r'\s*mantid[oa]s? o(s)? (texto|dispositivo)', n):
        return f'{nome} rejeitado — mantido o texto', False, (f'_{dtq[2]}_' if dtq and dtq[2] else '')
    if re.match(r'\s*(suprimid|retirad|excluid)[oa]s? o(s)? (texto|dispositivo)', n):
        return f'{nome} aprovado — retirado o texto', True, (f'_{dtq[2]}_' if dtq and dtq[2] else '')
    if dtq:
        extra = f'_{nome}_'
    res = 'APROVADO' if aprovada in (1, True) else ('REJEITADO' if aprovada in (0, False) else LACUNA)
    frase = re.split(r'[.;]\s', descricao)[0].strip().rstrip('.') if descricao else ''
    if not re.match(r'(aprovad|rejeitad|mantid|derrubad)', _norm(frase)):
        frase = f'{frase} — {res}' if frase else res
    return frase, aprovada, extra


def montar_resultado(v, buscar_item=None, nominal=True, prop_padrao=None):
    """(tipo, mensagem, texto_do_aviso) a partir de uma votação da API. `nominal=False`: votação simbólica
    (mensagem sem SIM/NÃO)."""
    from mensagem_aviso import classificar, extrair_proposicoes, montar, LACUNA
    descricao = ' '.join(str(v.get('descricao') or '').split())
    objeto = str(v.get('proposicaoObjeto') or '').strip()
    aprovada = v.get('aprovacao')
    if aprovada is None:
        aprovada = v.get('aprovado')
    placar = _placar(descricao) if nominal else None
    if nominal and not placar and v.get('id'):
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
    if not props:
        for pa in v.get('proposicoesAfetadas') or []:
            if pa.get('siglaTipo') and pa.get('numero') and pa.get('ano'):
                props = [(str(pa['siglaTipo']).upper(), str(pa['numero']), str(pa['ano']))]
                break
    if not props and v.get('id'):   # o id da votação começa pelo id da proposição (2662639-36)
        try:
            import requerimento_votado as rq
            p = rq.proposicao_por_id(rq.id_prop_da_votacao(v['id'])) if rq.id_prop_da_votacao(v['id']) else None
            if p and p[0] != 'REQ':
                props = [p]
        except Exception as e:
            logger.warning(f'[resultado] proposição da votação {v.get("id")}: {e}')
    if not props and prop_padrao:   # destaque sem proposição na descrição: a da votação vizinha
        props = [tuple(prop_padrao)]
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
    if not objeto and props and not extrair_proposicoes(descricao):
        objeto = '{} {}/{}'.format(*props[0])
    texto_aviso = f'{objeto} — {descricao}' if objeto and objeto not in descricao else descricao
    dtq = destaque(v.get('descUltimaAberturaVotacao'))
    if dtq:
        texto_aviso += f' [{" ".join(str(v["descUltimaAberturaVotacao"]).split())}]'

    req = v.get('_req')
    texto_aviso += marca_req(req)

    tipo, extras = classificar('Plenário', descricao)
    if tipo == 'resultado_req' and req and req.get('tipo'):
        extras['req'] = req['tipo']
        extras['autor'] = req.get('autor') or ''
    if not nominal:
        return _simbolica(tipo, extras, item, descricao, aprovada, texto_aviso, dtq)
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
    frase, aprovada, extra = _frase(descricao, aprovada, dtq)
    emoji = '✅' if aprovada in (1, True) else '❌'
    proj = f' — *{item["projeto"]}*' if item and item.get('projeto') else ''
    linha_abs = f'\n*Abstenção*: {placar["abs"]} votos' if placar.get('abs') else ''
    msg = (f'{emoji} *{frase}*{proj}' + (f'\n{extra}' if extra else '') +
           f'\n*SIM*: {placar.get("sim") or LACUNA} votos\n*NÃO*: {placar.get("nao") or LACUNA} votos{linha_abs}')
    return ('aprovado_nominal' if aprovada in (1, True) else 'rejeitado_nominal'), msg, texto_aviso


def _simbolica(tipo, extras, item, descricao, aprovada, texto_aviso, dtq=None):
    from mensagem_aviso import montar, LACUNA, _neg
    projeto = (item or {}).get('projeto') or ''
    ok = aprovada in (1, True)
    tipo_res = 'aprovado_simbolico' if ok else 'rejeitado_simbolico'
    if tipo in ('aprovado_nominal', 'rejeitado_nominal', 'aprovado_simbolico'):
        if ok:
            return tipo_res, montar('aprovado_simbolico', item, {}), texto_aviso
        return tipo_res, f'❌ O {_neg(projeto)} foi *REJEITADO SIMBOLICAMENTE*', texto_aviso
    if tipo == 'resultado_req':
        if ok:
            extras['resultado'] = 'aprovado_simbolico'
            return 'resultado_req', montar('resultado_req', item, extras), texto_aviso
        from mensagem_aviso import linha_autor
        return ('resultado_req', f'❌ O Requerimento de {_neg(extras.get("req"))} do {_neg(projeto)} '
                f'foi *REJEITADO SIMBOLICAMENTE*' + linha_autor(extras), texto_aviso)
    # Emenda / destaque / outros
    frase, aprovada, extra = _frase(descricao, aprovada, dtq)
    ok = aprovada in (1, True)
    tipo_res = 'aprovado_simbolico' if ok else 'rejeitado_simbolico'
    proj = f' — *{projeto}*' if projeto else ''
    extra = f'\n{extra}' if extra else ''
    return tipo_res, f'{"✅" if ok else "❌"} *{frase}*{proj}{extra}\n_Votação simbólica_', texto_aviso


# ─── Busca ───────────────────────────────────────────────────────────────────
def _eventos():
    import monitor_em_analise as mon
    mon._cache_eventos['t'] = 0 if time.time() - mon._cache_eventos.get('t', 0) > 120 else mon._cache_eventos['t']
    return mon._eventos_ativos()


_lock_procura = threading.Lock()


def procurar_uma_vez(desde):
    """Uma procura por vez (laço em segundo plano e botão "Buscar resultado" não publicam em dobro)."""
    with _lock_procura:
        return _procurar(desde)


def _procurar(desde):
    """Publica o resultado das votações registradas depois de `desde`. Devolve quantas NOMINAIS publicou
    (as simbólicas também são publicadas, mas não contam: a busca em segundo plano espera as nominais)."""
    import avisos_infoleg as av
    publicadas = 0
    ja = _ja_anunciadas()
    buscar = av._buscador(datetime.now(_BRT).strftime('%Y-%m-%d'))
    novas = []
    for ev in _eventos():
        try:
            vots = votacoes_do_evento(ev)
        except Exception as e:
            logger.warning(f'[resultado] votações do evento {ev}: {e}')
            continue
        # Proposição de cada votação: a do objeto/descrição ou, se não houver (destaques), a mais recente
        # do mesmo evento antes dela (ou a seguinte).
        from mensagem_aviso import extrair_proposicoes
        ordem = sorted(vots, key=lambda x: str(x.get('dataHoraRegistro') or ''))
        achadas = []
        for v in ordem:
            ps = extrair_proposicoes(str(v.get('proposicaoObjeto') or '')) or extrair_proposicoes(str(v.get('descricao') or ''))
            ps = [p for p in ps if p[0] != 'REQ'] or ps
            achadas.append(ps[0] if ps else None)
        for i, v in enumerate(ordem):
            if achadas[i]:
                continue
            ant = next((p for p in reversed(achadas[:i]) if p), None)
            v['_prop_padrao'] = ant or next((p for p in achadas[i + 1:] if p), None)
        for v in vots:
            vid = str(v.get('id') or '')
            dh = _parse_dh(v.get('dataHoraRegistro'))
            if not vid or vid in ja or (dh and dh < desde):
                continue
            novas.append((dh, vid, _completar(v)))
    if not novas:
        return 0
    novas.sort(key=lambda x: str(x[2].get('dataHoraRegistro') or ''))

    # Nominal = anunciada antes pelo Infoleg (cada anúncio vale para uma votação) ou com placar na API.
    # As que têm placar escolhem primeiro, para uma simbólica vizinha não "roubar" o anúncio.
    inicio = min((d for d, _, _ in novas if d), default=desde) - timedelta(seconds=JANELA_INICIO_S + 600)
    anuncios = anuncios_nominais(inicio)
    usados = _usados()
    nominal = {}
    for dh, vid, v in sorted(novas, key=lambda x: 0 if _placar(x[2].get('descricao')) else 1):
        anunciada = reivindicar_anuncio(dh, anuncios, usados)
        nominal[vid] = anunciada or bool(_placar(v.get('descricao')))
    _gravar_usados(usados)

    for dh, vid, v in novas:
        nom = nominal.get(vid, False)
        try:
            import requerimento_votado as rq
            generico = rq.eh_requerimento_generico(v.get('descricao'))
            if generico:
                v['_req'] = rq.identificar_votacao(v)
            tipo, msg, texto = montar_resultado(v, buscar, nominal=nom, prop_padrao=v.get('_prop_padrao'))
            aid = av.registrar_aviso(TITULO if nom else TITULO_SIMB, cortar_texto(texto), mensagem_pronta=(tipo, msg),
                                     deduplicar=False)   # dois destaques podem ter o mesmo texto
            if generico and not v.get('_req') and aid:
                rq.agendar(aid, v, lambda a, vv, _n=nom, _b=buscar: _atualizar_aviso(a, vv, _n, _b))
            if nom:
                publicadas += 1
            logger.info(f'[resultado] votação {vid} publicada ({"nominal" if nom else "simbólica"}, {tipo})')
        except Exception as e:
            logger.warning(f'[resultado] falha ao publicar votação {vid}: {e}')
        _marcar(vid)
        ja.add(vid)
    return publicadas


def _atualizar_aviso(aviso_id, v, nominal, buscar=None):
    """O requerimento foi identificado depois: refaz texto e mensagem do aviso (e envia, se automático)."""
    tipo, msg, texto = montar_resultado(v, buscar, nominal=nominal, prop_padrao=v.get('_prop_padrao'))
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('UPDATE infoleg_avisos SET texto = ?, mensagem = ?, tipo_msg = ? WHERE id = ?',
                  (cortar_texto(texto), msg, tipo, aviso_id))
        conn.commit()
    finally:
        conn.close()
    logger.info(f'[resultado] aviso {aviso_id}: requerimento identificado ({v["_req"]["tipo"]})')
    try:
        import whatsapp_envio
        whatsapp_envio.enviar_aviso(aviso_id, msg)
    except Exception as e:
        logger.warning(f'[resultado] envio do aviso {aviso_id} atualizado: {e}')


def _prop_do_aviso(texto, recebido_em, aviso_id, mensagem=''):
    from mensagem_aviso import extrair_proposicoes
    for fonte in (texto, mensagem):
        ps = [p for p in extrair_proposicoes(fonte or '') if p[0] != 'REQ']
        if ps:
            return ps[0]
    return prop_anterior(str(recebido_em), aviso_id) if recebido_em else None


def completar_texto_req(aviso_id):
    """Texto do aviso com o requerimento identificado (marcador {Req: ...}), ou None se não for resultado de
    requerimento genérico ou se a tramitação ainda não disser qual foi. A votação é achada pela ordem: o n-ésimo
    resultado de requerimento do dia da mesma proposição é a n-ésima votação de requerimento do dia na API."""
    import requerimento_votado as rq
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT id, titulo, texto, recebido_em, mensagem FROM infoleg_avisos WHERE id = ?', (aviso_id,))
        row = c.fetchone()
        if not row or row[1] not in TITULOS:
            return None
        dia = str(row[3])[:10]
        c.execute('SELECT id, texto, recebido_em, mensagem FROM infoleg_avisos WHERE titulo IN (?, ?) '
                  'AND recebido_em >= ? AND recebido_em < ? AND id <= ? ORDER BY id', (*TITULOS, dia, dia + 'T', aviso_id))
        do_dia = c.fetchall()
    finally:
        conn.close()
    v = v_do_texto(row[2])
    if v.get('_req') or not rq.eh_requerimento_generico(v.get('descricao')):
        return None
    prop = _prop_do_aviso(row[2], row[3], aviso_id, row[4])
    if not prop:
        return None
    # Quantos resultados de requerimento (identificados ou não) da mesma proposição vieram antes neste dia
    ordem = 0
    for aid, txt, rec, men in do_dia:
        if aid == aviso_id:
            break
        vv = v_do_texto(txt)
        if (vv.get('_req') or rq.eh_requerimento_generico(vv.get('descricao'))) and _prop_do_aviso(txt, rec, aid, men) == prop:
            ordem += 1
    try:
        pid = rq.id_da_proposicao(*prop)
        n = _norm(v.get('descricao'))
        req = rq.identificar(pid, dia, 1 if n.startswith('aprovad') else 0, ordem=ordem)
    except Exception as e:
        logger.warning(f'[resultado] identificação do requerimento do aviso {aviso_id}: {e}')
        return None
    if not req:
        return None
    texto = row[2] or ''
    from mensagem_aviso import extrair_proposicoes
    if not [p for p in extrair_proposicoes(texto) if p[0] != 'REQ']:
        texto = '{} {}/{} — {}'.format(*prop, texto)   # a proposição fica no texto (refazer a mensagem não a perde)
    return cortar_texto(f'{texto}{marca_req(req)}')


def completar_requerimentos_recentes(dias=7):
    """Na subida do app: resultados de requerimento sem dizer qual (últimos dias) ganham tipo e autor."""
    desde = (datetime.now(_BRT) - timedelta(days=dias)).strftime('%Y-%m-%d')
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT id, titulo, texto, recebido_em FROM infoleg_avisos WHERE titulo IN (?, ?) '
                  'AND recebido_em >= ? ORDER BY id', (*TITULOS, desde))
        avisos = c.fetchall()
    finally:
        conn.close()
    import requerimento_votado as rq
    feitos = 0
    for aid, tit, txt, rec in avisos:
        vv = v_do_texto(txt)
        if vv.get('_req') or not rq.eh_requerimento_generico(vv.get('descricao')):
            continue
        novo = completar_texto_req(aid)
        if not novo:
            continue
        tipo, msg, _ = montar_resultado(v_do_texto(novo), None, nominal=(tit == TITULO),
                                        prop_padrao=prop_anterior(str(rec), aid))
        conn = _get_conn()
        c = conn.cursor()
        try:
            c.execute('UPDATE infoleg_avisos SET texto = ?, mensagem = ?, tipo_msg = ? WHERE id = ?',
                      (novo, msg, tipo, aid))
            conn.commit()
        finally:
            conn.close()
        feitos += 1
    if feitos:
        logger.info(f'[resultado] requerimentos identificados em avisos antigos: {feitos}')


def prop_anterior(recebido_em, excluir_id=None):
    """Proposição do resultado publicado mais recente até `recebido_em` (para destaques sem proposição)."""
    from mensagem_aviso import extrair_proposicoes
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT id, texto FROM infoleg_avisos WHERE titulo IN (?, ?) AND recebido_em <= ? '
                  'ORDER BY recebido_em DESC, id DESC LIMIT 30', (*TITULOS, recebido_em))
        for aid, txt in c.fetchall():
            if aid == excluir_id:
                continue
            ps = [p for p in extrair_proposicoes(txt or '') if p[0] != 'REQ'] or extrair_proposicoes(txt or '')
            if ps:
                return ps[0]
    except Exception:
        pass
    finally:
        conn.close()
    return None


def corrigir_antigos():
    """Uma vez: avisos já publicados como "nominal" sem placar na descrição eram simbólicos."""
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT valor FROM app_config WHERE chave = ?', ('resultado_simb_corrigido_2',))
        if c.fetchone():
            return
        c.execute('SELECT id, texto, recebido_em FROM infoleg_avisos WHERE titulo IN (?, ?)', TITULOS)
        rows = c.fetchall()
        for aid, txt, rec in rows:
            if _placar(txt):
                continue
            tipo, msg, _ = montar_resultado(v_do_texto(txt), None, nominal=False,
                                            prop_padrao=prop_anterior(rec, aid))
            c.execute('UPDATE infoleg_avisos SET titulo = ?, mensagem = ?, tipo_msg = ? WHERE id = ?',
                      (TITULO_SIMB, msg, tipo, aid))
        c.execute('INSERT INTO app_config (chave, valor) VALUES (?, ?)', ('resultado_simb_corrigido_2', '1'))
        # 09/12: o 2º "Mantido o texto" (votação 2662639-69) caiu na regra de aviso repetido e não apareceu;
        # sai da lista de já anunciadas para o botão de buscar resultado publicá-lo.
        c.execute('SELECT valor FROM app_config WHERE chave = ?', ('votacoes_anunciadas',))
        r = c.fetchone()
        if r and r[0]:
            ja = [x for x in json.loads(r[0]) if x != '2662639-69']
            c.execute('UPDATE app_config SET valor = ? WHERE chave = ?', (json.dumps(ja), 'votacoes_anunciadas'))
        conn.commit()
    except Exception as e:
        logger.warning(f'[resultado] correção dos simbólicos antigos falhou: {e}')
    finally:
        conn.close()


def completar_destaques_0912():
    """Uma vez: os resultados do PL 6155/2026 de 09/12 ganham número e partido do destaque (detalhe da API)."""
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT valor FROM app_config WHERE chave = ?', ('destaques_0912',))
        if c.fetchone():
            return
        c.execute('INSERT INTO app_config (chave, valor) VALUES (?, ?)', ('destaques_0912', '1'))
        conn.commit()
        c.execute("SELECT id, titulo, texto, recebido_em FROM infoleg_avisos WHERE titulo IN (?, ?) "
                  "AND recebido_em >= '2026-12-09' AND recebido_em < '2026-12-10 06:00' ORDER BY id", TITULOS)
        avisos = [list(r) for r in c.fetchall()]
    finally:
        conn.close()
    try:
        r = requests.get(f'{API}/proposicoes/2662639/votacoes', headers=_HDR, timeout=20)
        r.raise_for_status()
        vots = sorted((x for x in r.json().get('dados') or [] if str(x.get('dataHoraRegistro', '')).startswith('2026-12-09')),
                      key=lambda x: str(x.get('dataHoraRegistro')))
        usados = set()
        for v in vots:
            _completar(v)
            if not destaque(v.get('descUltimaAberturaVotacao')):
                continue
            desc = ' '.join(str(v.get('descricao') or '').split())
            alvo = next((a for a in avisos if a[0] not in usados and '[' not in (a[2] or '')
                         and v_do_texto(a[2])['descricao'].strip() == desc), None)
            if not alvo:
                continue
            usados.add(alvo[0])
            tipo, msg, texto = montar_resultado(v, None, nominal=(alvo[1] == TITULO))
            conn = _get_conn()
            c = conn.cursor()
            try:
                c.execute('UPDATE infoleg_avisos SET texto = ?, mensagem = ?, tipo_msg = ? WHERE id = ?',
                          (cortar_texto(texto), msg, tipo, alvo[0]))
                conn.commit()
            finally:
                conn.close()
        logger.info(f'[resultado] destaques de 09/12 completados: {len(usados)}')
    except Exception as e:
        logger.warning(f'[resultado] completar destaques de 09/12 falhou: {e}')


def completar_destaques_recentes(desde='2026-12-09'):
    """Uma vez: resultados de destaque publicados desde `desde` sem a abertura da votação (texto cortado
    ou anterior à regra) ganham número e partido do destaque, buscados de novo na API."""
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT valor FROM app_config WHERE chave = ?', ('destaques_recentes_v1',))
        if c.fetchone():
            return
        c.execute('INSERT INTO app_config (chave, valor) VALUES (?, ?)', ('destaques_recentes_v1', '1'))
        conn.commit()
        c.execute('SELECT id, titulo, texto, recebido_em FROM infoleg_avisos WHERE titulo IN (?, ?) '
                  'AND recebido_em >= ? ORDER BY id', (*TITULOS, desde))
        avisos = [list(r) for r in c.fetchall()]
    finally:
        conn.close()
    # Só os que ainda não trazem o destaque legível no texto
    avisos = [a for a in avisos if not destaque(v_do_texto(a[2])['descUltimaAberturaVotacao'])]
    if not avisos:
        return
    feitos = 0
    try:
        dias = sorted({str(a[3])[:10] for a in avisos})
        r = requests.get(f'{API}/votacoes', headers=_HDR, timeout=30,
                         params={'dataInicio': dias[0], 'dataFim': dias[-1], 'idOrgao': 180,
                                 'ordem': 'ASC', 'ordenarPor': 'dataHoraRegistro', 'itens': 200})
        r.raise_for_status()
        vots = r.json().get('dados') or []
        usados = set()
        for v in vots:
            _completar(v)
            if not destaque(v.get('descUltimaAberturaVotacao')):
                continue
            desc = ' '.join(str(v.get('descricao') or '').split())
            dia = str(v.get('dataHoraRegistro') or '')[:10]
            alvo = None
            for a in avisos:
                if a[0] in usados or str(a[3])[:10] != dia:
                    continue
                d_av = v_do_texto(a[2])['descricao'].strip()
                if d_av and (d_av == desc or (len(d_av) >= 30 and desc.startswith(d_av))):
                    alvo = a
                    break
            if not alvo:
                continue
            usados.add(alvo[0])
            tipo, msg, texto = montar_resultado(v, None, nominal=(alvo[1] == TITULO),
                                                prop_padrao=prop_anterior(alvo[3], alvo[0]))
            conn = _get_conn()
            c = conn.cursor()
            try:
                c.execute('UPDATE infoleg_avisos SET texto = ?, mensagem = ?, tipo_msg = ? WHERE id = ?',
                          (cortar_texto(texto), msg, tipo, alvo[0]))
                conn.commit()
            finally:
                conn.close()
            feitos += 1
        logger.info(f'[resultado] destaques completados desde {desde}: {feitos}')
    except Exception as e:
        logger.warning(f'[resultado] completar destaques recentes falhou: {e}')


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
