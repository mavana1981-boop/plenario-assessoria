import sys, os, sqlite3
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import whatsapp_envio as wa

GRUPOS = [
    {'JID': '1@g.us', 'Name': 'Comunidade da Oposição', 'IsParent': True},
    {'JID': '2@g.us', 'Name': 'Comunidade da Oposição', 'IsDefaultSubGroup': True, 'LinkedParentJID': '1@g.us'},
    {'JID': '3@g.us', 'Name': 'Oposição CD SF Congresso Nacional.'},
    {'JID': '5@g.us', 'Name': 'Assessoria Oposição CD'},
    {'id': {'_serialized': '4@g.us'}, 'subject': 'Família'},
]

class Resp:
    def __init__(self, d): self.d = d; self.status_code = 200
    def raise_for_status(self): pass
    def json(self): return self.d

def test_resolver_e_enviar(tmp_path, monkeypatch):
    db = str(tmp_path / 't.db')
    get_conn = lambda: sqlite3.connect(db)
    c = get_conn()
    c.execute('CREATE TABLE app_config (chave TEXT PRIMARY KEY, valor TEXT)')
    c.execute('CREATE TABLE infoleg_avisos (id INTEGER PRIMARY KEY, envio_wa TEXT)')
    c.execute('INSERT INTO infoleg_avisos (id) VALUES (1), (2)'); c.commit(); c.close()
    wa.init(get_conn)
    monkeypatch.setenv('WAHA_API_KEY', 'k')
    monkeypatch.delenv('WAHA_GRUPOS', raising=False)
    enviados = []
    monkeypatch.setattr(wa.requests, 'get', lambda *a, **k: Resp(GRUPOS))
    monkeypatch.setattr(wa.requests, 'post', lambda url, **k: enviados.append(k['json']['chatId']) or Resp({}))
    monkeypatch.setattr(wa.time, 'sleep', lambda s: None)
    assert wa.resolver_grupos(forcar=True) == ['2@g.us', '3@g.us']   # comunidade → grupo de avisos
    assert not wa.pode_enviar('🔵 Em apreciação:\n\n* *_____*')
    wa._enviar(1, '🔵 Em apreciação: PL 1/2026')     # automático desligado (padrão): não envia
    assert enviados == []
    wa._enviar(1, '🔵 Em apreciação: PL 1/2026', manual=True)
    wa._enviar(2, '🔵 Em apreciação: PL 1/2026', manual=True)   # repetida
    assert enviados == ['2@g.us', '3@g.us']
    c = get_conn()
    st = dict(c.execute('SELECT id, envio_wa FROM infoleg_avisos').fetchall())
    assert st[1] == 'enviada a 2 de 2 grupo(s)' and 'repetida' in st[2]
    wa.definir_ativo(True)
    wa._enviar(1, 'outra')
    assert enviados[-2:] == ['2@g.us', '3@g.us'] and len(enviados) == 4
