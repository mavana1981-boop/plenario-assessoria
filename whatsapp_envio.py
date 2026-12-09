"""Envio automático das mensagens dos avisos para grupos de WhatsApp, via WAHA (serviço no Railway).

Variáveis no Railway (serviço do app):
- WAHA_URL      endereço do WAHA (padrão: http://waha.railway.internal:3000 — rede privada do projeto)
- WAHA_API_KEY  a mesma chave do serviço waha
- WAHA_SESSION  sessão do WAHA (padrão: default)
- WAHA_GRUPOS   nomes (ou IDs ...@g.us) dos grupos, separados por ";".
                Padrão: "Comunidade da Oposição;Oposição CD SF Congresso Nacional.".
                Para comunidade, a mensagem vai para o grupo de avisos dela.

Regras:
- Só envia mensagem completa (sem lacuna "_____"); as incompletas ficam para envio manual.
- A mesma mensagem não é enviada de novo em 30 min (o Infoleg e o monitor de "em análise" podem gerar a mesma).
- Por padrão NÃO envia sozinho: o usuário clica em "Enviar aos grupos". O envio automático é ligado
  pelo botão da tela /avisos; o estado fica em app_config (chave wa_envio_auto).
"""
import hashlib
import logging
import os
import re
import threading
import time
import unicodedata

import requests

logger = logging.getLogger(__name__)

_get_conn = None
_lock = threading.Lock()
_enviadas = {}          # hash da mensagem -> horário do envio
_grupos_cache = {'t': 0, 'ids': [], 'nomes': []}
JANELA_REPETICAO_S = 30 * 60
LACUNA = '_____'
GRUPOS_PADRAO = 'Comunidade da Oposição;Oposição CD SF Congresso Nacional.'


def _url():
    return (os.environ.get('WAHA_URL') or 'http://waha.railway.internal:3000').rstrip('/')


def _sessao():
    return os.environ.get('WAHA_SESSION') or 'default'


def _hdr():
    return {'X-Api-Key': os.environ.get('WAHA_API_KEY', ''), 'Content-Type': 'application/json'}


def configurado():
    return bool(os.environ.get('WAHA_API_KEY'))


def _norm(t):
    t = unicodedata.normalize('NFKD', (t or '').lower())
    return ' '.join(re.sub(r'[^a-z0-9 ]', ' ', ''.join(ch for ch in t if not unicodedata.combining(ch))).split())


# ─── Liga/desliga ────────────────────────────────────────────────────────────
def ativo():
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('SELECT valor FROM app_config WHERE chave = ?', ('wa_envio_auto',))
        r = c.fetchone()
        return (r[0] if r else '0') == '1'
    except Exception:
        return False
    finally:
        conn.close()


def definir_ativo(lig):
    conn = _get_conn()
    c = conn.cursor()
    try:
        c.execute('DELETE FROM app_config WHERE chave = ?', ('wa_envio_auto',))
        c.execute('INSERT INTO app_config (chave, valor) VALUES (?, ?)', ('wa_envio_auto', '1' if lig else '0'))
        conn.commit()
    finally:
        conn.close()


# ─── WAHA ────────────────────────────────────────────────────────────────────
def status_sessao():
    try:
        r = requests.get(f'{_url()}/api/sessions/{_sessao()}', headers=_hdr(), timeout=8)
        if r.status_code == 404:
            return 'SEM SESSÃO'
        r.raise_for_status()
        return (r.json() or {}).get('status') or '?'
    except Exception as e:
        return f'erro: {e}'


def garantir_sessao():
    """Cria/inicia a sessão no WAHA se ainda não existir ou estiver parada. Devolve o status."""
    st = status_sessao()
    try:
        if st == 'SEM SESSÃO':
            requests.post(f'{_url()}/api/sessions', headers=_hdr(), timeout=15,
                          json={'name': _sessao(), 'start': True}).raise_for_status()
        elif st in ('STOPPED', 'FAILED'):
            requests.post(f'{_url()}/api/sessions/{_sessao()}/start', headers=_hdr(), timeout=15)
        else:
            return st
        time.sleep(2)
        return status_sessao()
    except Exception as e:
        return f'erro: {e}'


def qr_png():
    r = requests.get(f'{_url()}/api/{_sessao()}/auth/qr', headers={**_hdr(), 'Accept': 'image/png'},
                     params={'format': 'image'}, timeout=15)
    r.raise_for_status()
    return r.content


def _campo(g, *nomes):
    for n in nomes:
        v = g.get(n)
        if isinstance(v, dict):
            v = v.get('_serialized') or v.get('user')
        if v:
            return str(v)
    return ''


def listar_grupos():
    """[{'id', 'nome', 'comunidade' (bool), 'pai' (id da comunidade), 'avisos' (bool)}]"""
    r = requests.get(f'{_url()}/api/{_sessao()}/groups', headers=_hdr(), timeout=30,
                     params={'exclude': 'participants', 'limit': 500})
    r.raise_for_status()
    dados = r.json()
    if isinstance(dados, dict):   # alguns motores devolvem {id: grupo}
        dados = list(dados.values())
    out = []
    for g in dados or []:
        if not isinstance(g, dict):
            continue
        meta = g.get('groupMetadata') if isinstance(g.get('groupMetadata'), dict) else g
        out.append({
            'id': _campo(g, 'id', 'JID', 'jid') or _campo(meta, 'id', 'JID'),
            'nome': _campo(meta, 'subject', 'Name', 'name') or _campo(g, 'name', 'subject', 'Name'),
            'comunidade': bool(meta.get('IsParent') or meta.get('isParentGroup') or meta.get('isCommunity')),
            'pai': _campo(meta, 'LinkedParentJID', 'parentGroup', 'linkedParent'),
            'avisos': bool(meta.get('IsDefaultSubGroup') or meta.get('isDefaultSubgroup')
                           or meta.get('isCommunityAnnounce') or meta.get('announceGroup')),
        })
    return [g for g in out if g['id']]


_VAZIAS = {'a', 'o', 'as', 'os', 'da', 'de', 'do', 'das', 'dos', 'na', 'no', 'nas', 'nos', 'e'}


def resolver_grupos(forcar=False):
    """IDs dos grupos de destino (cache de 30 min)."""
    if not forcar and _grupos_cache['ids'] and time.time() - _grupos_cache['t'] < 1800:
        return _grupos_cache['ids']
    alvos = [a.strip() for a in (os.environ.get('WAHA_GRUPOS') or GRUPOS_PADRAO).split(';') if a.strip()]
    grupos = None
    ids, nomes = [], []
    for alvo in alvos:
        if alvo.endswith('@g.us'):
            ids.append(alvo); nomes.append(alvo)
            continue
        if grupos is None:
            grupos = listar_grupos()
        n = _norm(alvo)
        palavras = {w for w in n.split() if w not in _VAZIAS}
        cand = ([g for g in grupos if _norm(g['nome']) == n]
                or [g for g in grupos if n and n in _norm(g['nome'])]
                # tolera "no"/"da"/pontuação a mais ou a menos no nome
                or [g for g in grupos if palavras and {w for w in _norm(g['nome']).split() if w not in _VAZIAS} == palavras])
        if not cand:
            logger.warning(f'[whatsapp] grupo não encontrado: {alvo!r}')
            continue
        g = next((x for x in cand if not x['comunidade']), None) or cand[0]
        if g['comunidade']:
            # Comunidade: posta no grupo de avisos dela
            filho = next((x for x in grupos if x['pai'] == g['id'] and x['avisos']), None) \
                or next((x for x in grupos if x['pai'] == g['id'] and _norm(x['nome']) == _norm(g['nome'])), None)
            if filho:
                g = filho
        ids.append(g['id']); nomes.append(g['nome'])
    _grupos_cache.update(t=time.time(), ids=ids, nomes=nomes)
    return ids


def enviar_texto(chat_id, texto):
    r = requests.post(f'{_url()}/api/sendText', headers=_hdr(), timeout=20,
                      json={'session': _sessao(), 'chatId': chat_id, 'text': texto})
    r.raise_for_status()
    return True


# ─── Uso pelos avisos ────────────────────────────────────────────────────────
def pode_enviar(mensagem):
    return bool(mensagem) and LACUNA not in mensagem


def _enviar(aviso_id, mensagem, manual=False):
    h = hashlib.sha1(mensagem.encode()).hexdigest()
    agora = time.time()
    with _lock:
        for k in [k for k, t in _enviadas.items() if agora - t > JANELA_REPETICAO_S]:
            _enviadas.pop(k, None)
        if h in _enviadas:
            _registrar(aviso_id, 'repetida — não reenviada')
            return
        _enviadas[h] = agora
    try:
        if not manual and not ativo():
            _enviadas.pop(h, None)
            _registrar(aviso_id, 'aguardando: clique em "Enviar aos grupos"')
            return
        ids = resolver_grupos()
        if not ids:
            _registrar(aviso_id, 'erro: grupos não encontrados no WhatsApp')
            return
        ok, erros = 0, []
        for i, gid in enumerate(ids):
            if i:
                time.sleep(2)
            try:
                enviar_texto(gid, mensagem)
                ok += 1
            except Exception as e:
                erros.append(str(e)[:120])
        st = f'enviada a {ok} de {len(ids)} grupo(s)' + (f' — erro: {"; ".join(erros)}' if erros else '')
        _registrar(aviso_id, st)
        logger.info(f'[whatsapp] aviso #{aviso_id}: {st}')
    except Exception as e:
        _enviadas.pop(h, None)
        _registrar(aviso_id, f'erro: {str(e)[:150]}')
        logger.warning(f'[whatsapp] aviso #{aviso_id}: {e}')


def _registrar(aviso_id, status):
    try:
        conn = _get_conn()
        c = conn.cursor()
        try:
            c.execute('UPDATE infoleg_avisos SET envio_wa = ? WHERE id = ?', (status, aviso_id))
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f'[whatsapp] não gravou status do aviso #{aviso_id}: {e}')


def enviar_aviso(aviso_id, mensagem):
    """Dispara o envio em segundo plano (não atrasa o recebimento do aviso)."""
    if not configurado() or not pode_enviar(mensagem):
        return
    threading.Thread(target=_enviar, args=(aviso_id, mensagem), daemon=True).start()


def init(get_conn):
    global _get_conn
    _get_conn = get_conn
