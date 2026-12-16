import sys, os, sqlite3
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import requerimento_votado as rq
import resultado_votacao as rv

# Tramitação do PL 5229/2025 em 16/12/2026 (trecho)
TRAMS = [
    {'sequencia': 82, 'dataHora': '2026-12-16T12:00', 'despacho': 'Discussão em turno único.'},
    {'sequencia': 83, 'dataHora': '2026-12-16T12:00', 'despacho': 'Votação do Requerimento do Dep. Pedro Uczai, que solicita votação nominal para o Requerimento'},
    {'sequencia': 84, 'dataHora': '2026-12-16T12:00', 'despacho': 'Rejeitado o Requerimento.'},
    {'sequencia': 85, 'dataHora': '2026-12-16T12:00', 'despacho': 'Votação do Requerimento do Dep. Predro Uczai, que solicita a retirada de pauta deste Projeto de Lei.'},
    {'sequencia': 86, 'dataHora': '2026-12-16T12:00', 'despacho': 'Rejeitado o Requerimento.'},
    {'sequencia': 90, 'dataHora': '2026-12-16T12:00', 'despacho': 'Votação do Requerimento do Dep. Sóstenes Cavalcante, que solicita o adiamento da discussão por uma sessão.'},
    {'sequencia': 91, 'dataHora': '2026-12-16T12:00', 'despacho': 'Rejeitado o Requerimento.'},
    {'sequencia': 96, 'dataHora': '2026-12-16T12:00', 'despacho': 'Votação do Requerimento do Dep. Sóstenes Cavalcante, que solicita o adiamento da votação por uma sessão.'},
    {'sequencia': 97, 'dataHora': '2026-12-16T12:00', 'despacho': 'Rejeitado o Requerimento.'},
]
VOTS = [
    {'id': '2572690-10', 'dataHoraRegistro': '2026-12-16T15:55:40', 'descricao': 'Rejeitado o Requerimento.', 'aprovacao': 0},
    {'id': '2572690-12', 'dataHoraRegistro': '2026-12-16T15:59:50', 'descricao': 'Rejeitado o Requerimento.', 'aprovacao': 0},
    {'id': '2572690-20', 'dataHoraRegistro': '2026-12-16T16:22:00', 'descricao': 'Rejeitado o Requerimento.', 'aprovacao': 0},
    {'id': '2572690-30', 'dataHoraRegistro': '2026-12-16T17:31:30', 'descricao': 'Rejeitado o Requerimento.', 'aprovacao': 0},
]


def _fake(monkeypatch, trams=TRAMS):
    monkeypatch.setattr(rq, 'votacoes_de_requerimento', lambda pid, dia: list(VOTS))
    monkeypatch.setattr(rq, 'tramitacao_do_dia', lambda pid, dia: list(trams))
    monkeypatch.setattr(rq, 'partido_do_deputado', lambda nome: {'Pedro Uczai': 'PT/SC', 'Sóstenes Cavalcante': 'PL/RJ'}.get(nome, ''))
    monkeypatch.setattr(rq, 'proposicao_por_id', lambda pid: ('PL', '5229', '2025'))
    monkeypatch.setattr(rq, 'id_da_proposicao', lambda s, n, a: '2572690')


def test_pares_e_tipos(monkeypatch):
    _fake(monkeypatch)
    r = [rq.identificar_votacao(v) for v in VOTS]
    assert r[0] == {'tipo': 'Votação Nominal do Requerimento de Retirada de Pauta', 'autor': 'Dep. Pedro Uczai (PT/SC)'}
    assert r[1]['tipo'] == 'Retirada de Pauta' and r[1]['autor'] == 'Dep. Predro Uczai'
    assert r[2]['tipo'] == 'Adiamento da Discussão por 1 sessão'
    assert r[3] == {'tipo': 'Adiamento da Votação por 1 sessão', 'autor': 'Dep. Sóstenes Cavalcante (PL/RJ)'}


def test_tramitacao_atrasada_nao_chuta(monkeypatch):
    _fake(monkeypatch, TRAMS[:5])
    assert rq.identificar_votacao(VOTS[2]) is None


def test_resultado_nao_bate_nao_chuta(monkeypatch):
    t = [dict(x) for x in TRAMS]
    t[2]['despacho'] = 'Aprovado o Requerimento.'
    _fake(monkeypatch, t)
    assert rq.identificar_votacao(VOTS[1]) is None


def test_mensagem_simbolica(monkeypatch):
    _fake(monkeypatch)
    v = dict(VOTS[1])
    v['_req'] = rq.identificar_votacao(v)
    tipo, msg, texto = rv.montar_resultado(v, None, nominal=False)
    assert tipo == 'resultado_req'
    assert msg == ('❌ O Requerimento de *Retirada de Pauta* do *PL 5229/2025* foi *REJEITADO SIMBOLICAMENTE*\n'
                   '_Autor: Dep. Predro Uczai_')
    # O texto guarda o requerimento: refazer a mensagem dá o mesmo resultado
    assert texto.startswith('PL 5229/2025 — Rejeitado o Requerimento.') and '{Req: Retirada de Pauta |' in texto
    assert rv.montar_resultado(rv.v_do_texto(texto), None, nominal=False)[1] == msg
    longo = rv.cortar_texto('PL 5229/2025 — ' + 'x' * 700 + ' {Req: Retirada de Pauta | Dep. Predro Uczai}')
    assert len(longo) <= rv.LIMITE_TEXTO and longo.endswith('{Req: Retirada de Pauta | Dep. Predro Uczai}')


def test_avisos_antigos(tmp_path, monkeypatch):
    _fake(monkeypatch)
    db = str(tmp_path / 't.db')
    con = sqlite3.connect(db)
    con.execute('CREATE TABLE infoleg_avisos (id INTEGER PRIMARY KEY, recebido_em TEXT, titulo TEXT, texto TEXT, '
                'hash TEXT, mensagem TEXT, tipo_msg TEXT)')
    msg = '❌ O Requerimento de *_____* do *PL 5229/2025* foi *REJEITADO SIMBOLICAMENTE*'
    for i, h in enumerate(['15:56:23', '16:00:40', '16:22:44', '17:32:07']):
        con.execute('INSERT INTO infoleg_avisos (recebido_em, titulo, texto, mensagem) VALUES (?,?,?,?)',
                    (f'2026-12-16 {h}', rv.TITULO_SIMB, 'Rejeitado o Requerimento.', msg))
    con.commit(); con.close()
    monkeypatch.setattr(rv, '_get_conn', lambda: sqlite3.connect(db))
    monkeypatch.setattr(rv, 'datetime', type('D', (), {'now': staticmethod(lambda tz=None: __import__('datetime').datetime(2026, 12, 16, 18, 0))}))
    rv.completar_requerimentos_recentes()
    msgs = [r[0] for r in sqlite3.connect(db).execute('SELECT mensagem FROM infoleg_avisos ORDER BY id')]
    assert '*Votação Nominal do Requerimento de Retirada de Pauta*' in msgs[0]
    assert '*Retirada de Pauta*' in msgs[1]
    assert '*Adiamento da Discussão por 1 sessão*' in msgs[2]
    assert '*Adiamento da Votação por 1 sessão*' in msgs[3] and 'Sóstenes Cavalcante (PL/RJ)' in msgs[3]
