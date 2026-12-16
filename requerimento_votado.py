"""Qual requerimento foi votado.

A API de votações só diz "Rejeitado o Requerimento." nas votações de requerimentos de procedimento (retirada
de pauta, adiamento, votação nominal...), sem tipo nem autor. Quem diz qual foi é a tramitação da proposição,
que o Plenário registra durante a sessão em pares:

    "Votação do Requerimento do Dep. Pedro Uczai, que solicita a retirada de pauta deste Projeto de Lei."
    "Rejeitado o Requerimento."

O n-ésimo par do dia corresponde à n-ésima votação de requerimento do dia da mesma proposição na API (o id
da votação começa pelo id da proposição: 2662639-36 → proposição 2662639). Só vale se os resultados batem
(aprovado/rejeitado) em todos os pares até ali; senão não se arrisca um palpite.
"""
import logging
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta

import requests

logger = logging.getLogger(__name__)

API = 'https://dadosabertos.camara.leg.br/api/v2'
_HDR = {'Accept': 'application/json', 'User-Agent': 'PautaPlenario/1.0 (Liderança da Oposição - Câmara dos Deputados)'}

_cache = {}


def _norm(t):
    t = unicodedata.normalize('NFKD', (t or '').lower())
    return ' '.join(''.join(ch for ch in t if not unicodedata.combining(ch)).split())


def _get(url, params=None, timeout=20):
    r = requests.get(url, headers=_HDR, params=params, timeout=timeout)
    r.raise_for_status()
    return r.json().get('dados')


# ─── Proposição ──────────────────────────────────────────────────────────────
def id_da_proposicao(sigla, num, ano):
    k = ('id', sigla, str(num), str(ano))
    if k not in _cache:
        dados = _get(f'{API}/proposicoes', {'siglaTipo': sigla, 'numero': num, 'ano': ano}) or []
        _cache[k] = str(dados[0]['id']) if dados else None
    return _cache[k]


def proposicao_por_id(pid):
    """(sigla, número, ano) da proposição."""
    k = ('prop', str(pid))
    if k not in _cache:
        d = _get(f'{API}/proposicoes/{pid}') or {}
        _cache[k] = ((str(d.get('siglaTipo')).upper(), str(d.get('numero')), str(d.get('ano')))
                     if d.get('siglaTipo') and d.get('numero') and d.get('ano') else None)
    return _cache[k]


def id_prop_da_votacao(vid):
    m = re.match(r'(\d+)-\d+$', str(vid or ''))
    return m.group(1) if m else None


# ─── Votações e tramitação ───────────────────────────────────────────────────
def eh_requerimento_generico(descricao):
    """"Rejeitado o Requerimento." — resultado de requerimento sem dizer qual."""
    n = _norm(descricao)
    return bool(re.match(r'(aprovad|rejeitad)[oa]s?\b.{0,40}\brequerimento\b', n)) and 'urgencia' not in n


def votacoes_de_requerimento(pid, dia):
    vots = _get(f'{API}/proposicoes/{pid}/votacoes') or []
    out = [v for v in vots if str(v.get('dataHoraRegistro') or '').startswith(dia)
           and eh_requerimento_generico(v.get('descricao'))]
    return sorted(out, key=lambda v: str(v.get('dataHoraRegistro') or ''))


_RE_VOTACAO_REQ = re.compile(
    r'Vota[cç][aã]o d[oa]s?\s+Requerimentos?\s+d[oa]s?\s+(.+?),\s*(?:que|o qual|a qual)\s+(?:solicita|requer|pede)\s+(.+)$',
    re.I)


def pares_da_tramitacao(trams):
    """[{autor, pedido, aprovado}] na ordem da tramitação."""
    pares, atual = [], None
    for t in sorted(trams, key=lambda x: (int(x.get('sequencia') or 0), str(x.get('dataHora') or ''))):
        d = ' '.join(str(t.get('despacho') or '').split())
        m = _RE_VOTACAO_REQ.search(d)
        if m:
            atual = {'autor': m.group(1).strip(), 'pedido': m.group(2).strip().rstrip('.')}
            continue
        n = _norm(d)
        if atual and re.match(r'(aprovad|rejeitad)[oa]s? o requerimento', n):
            atual['aprovado'] = n.startswith('aprovad')
            pares.append(atual)
            atual = None
    return pares


def tramitacao_do_dia(pid, dia):
    fim = (datetime.strptime(dia, '%Y-%m-%d') + timedelta(days=1)).strftime('%Y-%m-%d')
    trams = _get(f'{API}/proposicoes/{pid}/tramitacoes', {'dataInicio': dia, 'dataFim': fim}) or []
    return [t for t in trams if str(t.get('dataHora') or '').startswith(dia)]


# ─── Tipo e autor ────────────────────────────────────────────────────────────
def tipo_do_pedido(pedido):
    n = _norm(pedido)
    if 'votacao nominal' in n:
        return 'Votação Nominal'
    if re.search(r'retirada? (de|da) pauta|retirada da materia da ordem do dia', n):
        return 'Retirada de Pauta'
    m = re.search(r'adiamento d[ae] (discussao|votacao)(?: por (\w+) sess(?:ao|oes))?', n)
    if m:
        base = 'Adiamento da Discussão' if m.group(1) == 'discussao' else 'Adiamento da Votação'
        qtd = {'uma': '1', 'duas': '2', 'tres': '3', 'quatro': '4', 'cinco': '5'}.get(m.group(2), m.group(2))
        return f'{base} por {qtd} {"sessão" if qtd == "1" else "sessões"}' if qtd else base
    if re.search(r'encerramento d[ao] encaminhamento', n):
        return 'Encerramento do Encaminhamento da Votação'
    if re.search(r'encerramento d[ae] discussao', n):
        return 'Encerramento da Discussão'
    if 'artigo por artigo' in n:
        return 'Votação Artigo por Artigo'
    if re.search(r'votacao (em globo|por grupos?)', n):
        return 'Votação em Globo'
    if 'preferencia' in n:
        return 'Preferência'
    if 'urgencia' in n:
        return 'Urgência'
    p = re.sub(r'^(?:a|o|as|os)\s+', '', pedido.strip(), flags=re.I)
    p = re.sub(r'\s+(?:deste|desta|do presente|da presente)\s+.*$', '', p, flags=re.I)
    return (p[:1].upper() + p[1:])[:80]


def _tipo_com_referencia(pares, i):
    tipo = tipo_do_pedido(pares[i]['pedido'])
    if tipo == 'Votação Nominal':
        alvo = re.search(r'requerimento\s+de\s+(.+)', pares[i]['pedido'], re.I)
        ref = tipo_do_pedido(alvo.group(1)) if alvo else ''
        if not ref and i + 1 < len(pares):   # "votação nominal para o Requerimento": é o requerimento seguinte
            ref = tipo_do_pedido(pares[i + 1]['pedido'])
        if ref and ref != 'Votação Nominal':
            tipo = f'Votação Nominal do Requerimento de {ref}'
    return tipo


def partido_do_deputado(nome):
    k = ('dep', _norm(nome))
    if k in _cache:
        return _cache[k]
    sig = ''
    try:
        dados = _get(f'{API}/deputados', {'nome': nome, 'ordem': 'ASC', 'ordenarPor': 'nome'}, timeout=12) or []
        alvo = [d for d in dados if _norm(d.get('nome')) == _norm(nome)] or (dados if len(dados) == 1 else [])
        if alvo:
            sig = f'{alvo[0].get("siglaPartido")}/{alvo[0].get("siglaUf")}'
    except Exception as e:
        logger.warning(f'[requerimento] partido de {nome}: {e}')
    _cache[k] = sig
    return sig


def formatar_autor(autor):
    """"Dep. Pedro Uczai" → "Dep. Pedro Uczai (PT/SC)"."""
    a = ' '.join(str(autor or '').split())
    if not a:
        return ''
    if re.search(r'\([A-Za-z]+\s*/\s*[A-Z]{2}\)', a):
        return a
    m = re.match(r'(Dep(?:\.|utad[oa])?\s+)(.+?)(?:\s*,.*)?$', a, re.I)
    if not m:
        return a
    nome = m.group(2).strip()
    sig = partido_do_deputado(nome)
    return f'Dep. {nome}' + (f' ({sig})' if sig else '')


# ─── Identificação ───────────────────────────────────────────────────────────
def identificar(pid, dia, aprovada, vid=None, ordem=None):
    """{'tipo', 'autor'} do requerimento votado, ou None se ainda não dá para saber com segurança.
    Qual votação: `vid` (id da votação na API) ou `ordem` (0 = 1ª votação de requerimento do dia da proposição)."""
    if not pid or not dia:
        return None
    dia = str(dia)[:10]
    vots = votacoes_de_requerimento(pid, dia)
    if not vots:
        return None
    if vid:
        k = next((i for i, v in enumerate(vots) if str(v.get('id')) == str(vid)), None)
    else:
        k = ordem if ordem is not None and 0 <= ordem < len(vots) else None
    if k is None:
        return None
    pares = pares_da_tramitacao(tramitacao_do_dia(pid, dia))
    if len(pares) <= k:
        return None
    for i in range(k + 1):   # os resultados têm de bater até aqui
        ap = vots[i].get('aprovacao')
        if ap is None or bool(ap) != pares[i]['aprovado']:
            logger.info(f'[requerimento] tramitação não bate com as votações de {pid} em {dia} (posição {i})')
            return None
    if aprovada is not None and bool(aprovada) != pares[k]['aprovado']:
        return None
    return {'tipo': _tipo_com_referencia(pares, k), 'autor': formatar_autor(pares[k]['autor'])}


def identificar_votacao(v):
    """Para uma votação da API ("Rejeitado o Requerimento."): {'tipo', 'autor'} ou None."""
    if not eh_requerimento_generico(v.get('descricao')):
        return None
    vid = v.get('id')
    pid = id_prop_da_votacao(vid)
    try:
        return identificar(pid, str(v.get('dataHoraRegistro') or '')[:10], v.get('aprovacao'), vid=vid)
    except Exception as e:
        logger.warning(f'[requerimento] identificação da votação {vid}: {e}')
        return None


# ─── Nova tentativa depois (a tramitação pode atrasar alguns minutos) ────────
INTERVALO_S = 60
PRAZO_S = 45 * 60
_pendentes = {}   # aviso_id -> (votação, prazo)
_lock = threading.Lock()
_rodando = {'sim': False}


def agendar(aviso_id, v, ao_identificar):
    """Tenta de novo a cada minuto; quando achar, chama `ao_identificar(aviso_id, v_com_req)`."""
    with _lock:
        _pendentes[aviso_id] = (dict(v), time.time() + PRAZO_S)
        if _rodando['sim']:
            return
        _rodando['sim'] = True

    def laco():
        try:
            while True:
                time.sleep(INTERVALO_S)
                with _lock:
                    itens = list(_pendentes.items())
                    if not itens:
                        _rodando['sim'] = False
                        return
                for aid, (vv, prazo) in itens:
                    req = identificar_votacao(vv)
                    if req or time.time() > prazo:
                        with _lock:
                            _pendentes.pop(aid, None)
                    if req:
                        vv['_req'] = req
                        try:
                            ao_identificar(aid, vv)
                        except Exception as e:
                            logger.warning(f'[requerimento] atualização do aviso {aid}: {e}')
        except Exception as e:
            logger.warning(f'[requerimento] laço parou: {e}')
            with _lock:
                _rodando['sim'] = False
    threading.Thread(target=laco, daemon=True, name='requerimento-votado').start()
