"""Anúncio automático da matéria em análise no Plenário.

Durante a sessão, a página www.camara.leg.br/evento-legislativo/{id} mostra o bloco "Propostas em análise"
com a matéria que está sendo apreciada naquele momento. Este módulo lê essa página a cada ~30 s (só nas
sessões deliberativas do dia) e, quando aparece uma matéria nova no bloco, publica um aviso na tela
/avisos (com Web Push) já com a mensagem no modelo "Apresentação" do botão "Mensagens Plenário".

O monitor só fica ligado entre os avisos do Infoleg "Iniciada a Ordem do Dia" e "Encerrada a Ordem do Dia"
(ou "Encerrada a sessão"); fora disso não abre página nenhuma.

Só o anúncio da matéria: resultados, votações etc. continuam vindo do Infoleg.
Cada matéria é anunciada uma vez por sessão (o que já foi anunciado fica guardado em app_config,
para não repetir depois de um deploy/reinício).
"""
import json
import logging
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

_BRT = timezone(timedelta(hours=-3))
INTERVALO_S = 30
_HDR = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36',
    'Accept': 'text/html,application/xhtml+xml,*/*',
    'Accept-Language': 'pt-BR,pt;q=0.9',
}
_RE_COD = re.compile(r'\b(PLP|PLN|PLV|PEC|MPV|PDL|PDC|PRC|PL|REQ|RCP|INC|MSC|PFC|EMS|SUG)\s*(\d[\d.]*)\s*/\s*(\d{4})\b')

_fetch_eventos = None
_get_conn = None
_use_pg = False
_ultimo_estado = {}   # evento_id -> {'quando', 'itens', 'erro'} (diagnóstico)


def _norm(t):
    t = unicodedata.normalize('NFKD', (t or '').lower())
    return ' '.join(''.join(ch for ch in t if not unicodedata.combining(ch)).split())


# ─── Leitura da página ───────────────────────────────────────────────────────
def _eh_titulo_em_analise(tag):
    if tag.name not in ('h1', 'h2', 'h3', 'h4', 'h5', 'strong', 'span', 'div', 'p', 'button', 'a'):
        return False
    txt = _norm(tag.get_text(' ', strip=True))
    if len(txt) > 40:
        return False
    return bool(re.match(r'^propostas? em analise\b', txt))


def _depois_do_rotulo(texto, rotulo):
    m = re.search(rotulo + r'\s*:?\s*(.+?)(?=\s*(?:Autor(?:es|a)?|Relator(?:a)?|Pareceres?|Parecer)\s*:|$)',
                  texto, re.I | re.S)
    return ' '.join(m.group(1).split()).strip(' -–;') if m else ''


def _ler_item(bloco, link):
    """Dados de uma matéria a partir do <li> (ou bloco equivalente) que contém o link."""
    cod = _RE_COD.search(link.get_text(' ', strip=True))
    sigla, num, ano = cod.group(1), cod.group(2).replace('.', '').lstrip('0') or '0', cod.group(3)
    texto = ' '.join((bloco or link).get_text(' ', strip=True).split())
    # Ementa: o que vem depois do código e antes de "Autor:"
    pos = texto.find(link.get_text(' ', strip=True))
    resto = texto[pos + len(link.get_text(' ', strip=True)):] if pos >= 0 else texto
    ementa = re.split(r'\s*(?:Autor(?:es|a)?|Relator(?:a)?)\s*:', resto, maxsplit=1)[0].strip(' -–:')
    return {
        'sigla': sigla, 'numero': num, 'ano': ano, 'projeto': f'{sigla} {num}/{ano}',
        'ementa': ementa,
        'autor': _depois_do_rotulo(resto, r'Autor(?:es|a)?'),
        'relator': _depois_do_rotulo(resto, r'Relator(?:a)?'),
    }


def extrair_em_analise(html):
    """Lista as matérias do bloco "Propostas em análise" (vazia quando o bloco não existe)."""
    soup = BeautifulSoup(html or '', 'html.parser')
    for t in soup(['script', 'style', 'noscript']):
        t.decompose()
    titulo = None
    for tag in soup.find_all(True):
        if _eh_titulo_em_analise(tag):
            titulo = tag
            # prefere o elemento mais interno com o texto
            while True:
                filho = next((f for f in titulo.find_all(True, recursive=False) if _eh_titulo_em_analise(f)), None)
                if not filho:
                    break
                titulo = filho
            break
    if not titulo:
        return []

    # Onde termina o bloco: no próximo título de seção (h2/h3 ou "info-reveal__title"), que não seja este.
    def _fim(el):
        if el is titulo or not getattr(el, 'name', None):
            return False
        cls = ' '.join(el.get('class') or [])
        if el.name in ('h1', 'h2', 'h3') or 'info-reveal__title' in cls:
            return bool(el.get_text(strip=True)) and not _eh_titulo_em_analise(el)
        return False

    # Se o bloco é recolhível (botão com data-target), a lista está no alvo.
    alvo = None
    botao = titulo.find_next('button', class_=re.compile('toggle'))
    if botao and botao.get('data-target'):
        cand = soup.find(id=botao['data-target'].lstrip('#'))
        # só vale se o botão vem antes do próximo título de seção
        if cand is not None:
            prox = next((el for el in titulo.find_all_next(True) if _fim(el)), None)
            if prox is None or botao in prox.find_all_previous('button'):
                alvo = cand

    links = []
    if alvo is not None:
        links = [a for a in alvo.find_all('a') if _RE_COD.search(a.get_text(' ', strip=True))]
    else:
        for el in titulo.find_all_next(True):
            if _fim(el):
                break
            if el.name == 'a' and _RE_COD.search(el.get_text(' ', strip=True)):
                links.append(el)

    itens, vistos = [], set()
    for a in links:
        bloco = a.find_parent('li') or a.find_parent('div') or a.parent
        it = _ler_item(bloco, a)
        if it['projeto'] in vistos:
            continue
        # link de "pareceres", "inteiro teor" etc. dentro do item: só conta o primeiro código de cada <li>
        vistos.add(it['projeto'])
        itens.append(it)
    return itens


def ler_evento(evento_id, timeout=12):
    r = requests.get(f'https://www.camara.leg.br/evento-legislativo/{evento_id}', headers=_HDR, timeout=timeout)
    r.raise_for_status()
    return extrair_em_analise(r.text)


# ─── Estado (o que já foi anunciado) ─────────────────────────────────────────
def _chave(evento_id):
    return f'em_analise_{evento_id}'


def _ja_anunciados(evento_id):
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT valor FROM app_config WHERE chave = ?', (_chave(evento_id),))
        r = c.fetchone()
        return set(json.loads(r[0])) if r and r[0] else set()
    except Exception:
        return set()
    finally:
        conn.close()


def _salvar_anunciados(evento_id, codigos):
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('DELETE FROM app_config WHERE chave = ?', (_chave(evento_id),))
        c.execute('INSERT INTO app_config (chave, valor) VALUES (?, ?)',
                  (_chave(evento_id), json.dumps(sorted(codigos))))
        conn.commit()
    finally:
        conn.close()


# ─── Mensagem ────────────────────────────────────────────────────────────────
def _item_da_pauta(evento_id, it):
    """Dados da matéria na pauta guardada do próprio evento (resumo da IA, ementa completa etc.)."""
    try:
        import avisos_infoleg as av
        from mensagem_aviso import extrair_proposicoes
        conn = _get_conn()
        c = conn.cursor()
        try:
            c.execute('SELECT json_pauta FROM pauta_cache_db WHERE evento_id = ?', (str(evento_id),))
            r = c.fetchone()
        finally:
            conn.close()
        itens = json.loads(r[0] or '[]') if r else []
        alvo = (it['sigla'], it['numero'], it['ano'])
        for p in itens:
            orig = (p.get('projeto_original') or p.get('projeto') or '').split(' ao ')[0]
            if alvo in extrair_proposicoes(orig):
                return av._dados_item(str(evento_id), p, it['projeto'])
        # Não está na pauta deste evento: tenta as pautas recentes (mesma busca dos avisos do Infoleg)
        return av._buscador(datetime.now(_BRT).strftime('%Y-%m-%d'))(it['sigla'], it['numero'], it['ano'], None)
    except Exception as e:
        logger.warning(f'[em-analise] busca na pauta falhou para {it["projeto"]}: {e}')
        return None


def montar_mensagem(evento_id, it):
    from mensagem_aviso import montar
    item = dict(_item_da_pauta(evento_id, it) or {})
    item['projeto'] = it['projeto']
    for campo in ('ementa', 'autor', 'relator'):
        if not (item.get(campo) or '').strip() or item.get(campo) in ('N/D', 'Não atribuído'):
            item[campo] = it.get(campo) or item.get(campo) or ''
    return montar('apresentacao', item, {})


def _anunciar(evento_id, it):
    from avisos_infoleg import registrar_aviso, TITULO_EM_ANALISE
    msg = montar_mensagem(evento_id, it)
    ementa = it.get('ementa') or ''
    texto = f'{it["projeto"]}' + (f' — {ementa}' if ementa else '')
    return registrar_aviso(TITULO_EM_ANALISE, texto[:600], mensagem_pronta=('apresentacao', msg))


# ─── Laço ────────────────────────────────────────────────────────────────────
_cache_eventos = {'t': 0, 'chave': None, 'ids': []}


def _eventos_ativos():
    agora = datetime.now(_BRT)
    chave = agora.strftime('%Y-%m-%d %H')
    # A lista de sessões muda pouco: consulta no máximo a cada 5 min (a fonte reserva do site é pesada)
    if _cache_eventos['chave'] == chave[:10] and time.time() - _cache_eventos['t'] < 300:
        return _cache_eventos['ids']
    ids = _consultar_eventos(agora)
    _cache_eventos.update(t=time.time(), chave=chave[:10], ids=ids)
    return ids


def _consultar_eventos(agora):
    datas = [agora.strftime('%Y-%m-%d')]
    if agora.hour < 6:   # sessão que atravessou a meia-noite
        datas.insert(0, (agora - timedelta(days=1)).strftime('%Y-%m-%d'))
    out = []
    for d in datas:
        try:
            for ev in _fetch_eventos(d) or []:
                sit = _norm(ev.get('situacao'))
                if any(p in sit for p in ('encerrad', 'cancelad', 'adiad')):
                    continue
                out.append(str(ev.get('id')))
        except Exception as e:
            logger.warning(f'[em-analise] eventos de {d}: {e}')
    return list(dict.fromkeys(out))


# Janela de monitoramento: do aviso "Iniciada a Ordem do Dia" do Infoleg até "Encerrada a Ordem do Dia"
# (ou "Encerrada a sessão"). Uma Ordem do Dia aberta há mais de 16 h sem encerramento é ignorada,
# para o monitor não ficar ligado se o aviso de encerramento não chegar.
JANELA_MAX_H = 16
_estado_ordem = {'aberta': False, 'desde': ''}


def ordem_do_dia_aberta():
    limite = (datetime.now(_BRT) - timedelta(hours=JANELA_MAX_H)).strftime('%Y-%m-%d %H:%M:%S')
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute("SELECT tipo_msg, recebido_em FROM infoleg_avisos "
                  "WHERE tipo_msg IN ('iniciada', 'encerrada_ordem', 'encerrada_sessao') AND recebido_em >= ? "
                  "ORDER BY id DESC LIMIT 1", (limite,))
        r = c.fetchone()
    finally:
        conn.close()
    aberta = bool(r and r[0] == 'iniciada')
    if aberta != _estado_ordem['aberta']:
        logger.info(f'[em-analise] Ordem do Dia {"aberta" if aberta else "fechada"} — monitor '
                    f'{"ligado" if aberta else "desligado"}')
        if aberta:
            _cache_eventos['t'] = 0   # relê a lista de sessões na hora
    _estado_ordem.update(aberta=aberta, desde=(r[1] if aberta else ''))
    return aberta


_lock_verif = threading.Lock()


def _verificar_eventos():
    """Lê as sessões ativas e anuncia o que for novo. Devolve [{evento, em_analise, novos, erro}]."""
    resumo = []
    with _lock_verif:
        for ev_id in _eventos_ativos():
            info = {'evento': ev_id, 'em_analise': [], 'novos': [], 'erro': ''}
            resumo.append(info)
            try:
                itens = ler_evento(ev_id)
                _ultimo_estado[ev_id] = {'quando': datetime.now(_BRT).strftime('%H:%M:%S'),
                                        'itens': [i['projeto'] for i in itens], 'erro': ''}
            except Exception as e:
                _ultimo_estado[ev_id] = {'quando': datetime.now(_BRT).strftime('%H:%M:%S'), 'itens': [], 'erro': str(e)}
                info['erro'] = str(e)
                continue
            info['em_analise'] = [i['projeto'] for i in itens]
            if not itens:
                continue
            ja = _ja_anunciados(ev_id)
            novos = [i for i in itens if i['projeto'] not in ja]
            for it in novos:
                try:
                    _anunciar(ev_id, it)
                    info['novos'].append(it['projeto'])
                    logger.info(f'[em-analise] evento {ev_id}: anunciado {it["projeto"]}')
                except Exception as e:
                    logger.warning(f'[em-analise] falha ao anunciar {it["projeto"]}: {e}')
                ja.add(it['projeto'])
            if novos:
                _salvar_anunciados(ev_id, ja)
    return resumo


def verificar_uma_vez():
    try:
        if not ordem_do_dia_aberta():
            return
    except Exception as e:
        logger.warning(f'[em-analise] não consegui ler a situação da Ordem do Dia: {e}')
        return
    _verificar_eventos()
    _procurar_resultados()


# Resultados de votação (nominais e simbólicas): as simbólicas não têm aviso no Infoleg, então, com a
# Ordem do Dia aberta, a API de votações é consultada a cada minuto.
RESULTADOS_S = 60
_ultima_busca_resultados = {'t': 0}


def _procurar_resultados():
    if time.time() - _ultima_busca_resultados['t'] < RESULTADOS_S:
        return
    _ultima_busca_resultados['t'] = time.time()
    try:
        import resultado_votacao as rv
        n = rv.procurar_uma_vez(datetime.now(_BRT) - timedelta(minutes=90))
        if n:
            logger.info(f'[em-analise] {n} resultado(s) nominal(is) publicado(s) pela busca periódica')
    except Exception as e:
        logger.warning(f'[em-analise] busca periódica de resultados falhou: {e}')


def verificar_agora():
    """Botão de atualizar da tela /avisos: lê a página da sessão já, mesmo fora da Ordem do Dia."""
    _cache_eventos['t'] = 0
    return _verificar_eventos()


def _laco():
    time.sleep(20)  # deixa o app subir
    while True:
        try:
            verificar_uma_vez()
        except Exception as e:
            logger.warning(f'[em-analise] ciclo falhou: {e}')
        time.sleep(INTERVALO_S)


def estado():
    return {'ordem_do_dia_aberta': _estado_ordem['aberta'], 'aberta_desde': _estado_ordem['desde'],
            'leituras': dict(_ultimo_estado)}


def iniciar(fetch_eventos, get_conn, use_postgres):
    global _fetch_eventos, _get_conn, _use_pg
    _fetch_eventos, _get_conn, _use_pg = fetch_eventos, get_conn, use_postgres
    threading.Thread(target=_laco, daemon=True, name='monitor-em-analise').start()
    logger.info('✅ Monitor de "Propostas em análise" iniciado')
