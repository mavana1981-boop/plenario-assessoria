import sys, os, json, sqlite3
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import resultado_votacao as rv
from mensagem_aviso import gerar_mensagem

ITEM = {'projeto': 'PL 6155/2026', 'resumo': 'Cria a CIDE-Digital'}
busca = lambda s, n, a, o: dict(ITEM) if (n, a) == ('6155', '2026') else None

def test_fim_de_votacao():
    assert rv.eh_fim_de_votacao_nominal('Infoleg', 'Plenário: Votação nominal encerrada às 22:20 - SUBSTITUTIVO OFERECIDO PELO RELATOR')
    assert gerar_mensagem('Infoleg', 'Plenário: Votação nominal encerrada às 22:20 - SUBSTITUTIVO OFERECIDO PELO RELATOR') == (None, '')
    assert gerar_mensagem('Infoleg', 'Plenário: Votação nominal do PL 1/2026')[0] == 'votacao'

def test_substitutivo_aprovado():
    v = {'id': '1', 'proposicaoObjeto': 'PL 6155/2026', 'aprovacao': 1,
         'descricao': 'Aprovado o Substitutivo oferecido pelo Relator. Sim: 301; não: 120; abstenção: 2; total: 423.'}
    tipo, msg, txt = rv.montar_resultado(v, busca)
    assert tipo == 'aprovado_nominal'
    assert msg == '✅ O *Substitutivo ao PL 6155/2026* foi *APROVADO*\n*SIM*: 301 votos\n*NÃO*: 120 votos\n*Abstenção*: 2 votos'

def test_requerimento_rejeitado():
    v = {'id': '2', 'proposicaoObjeto': 'REQ 4636/2026 => PL 6147/2026', 'aprovacao': 0,
         'descricao': 'Rejeitado o Requerimento de Urgência. Sim: 150; não: 280; abstenção: 0; total: 430.'}
    tipo, msg, _ = rv.montar_resultado(v, None)
    assert tipo == 'resultado_req'
    assert msg.startswith('❌ O Requerimento de *Urgência* do *PL 6147/2026* foi *REJEITADO*')
    assert '*SIM*: 150 votos' in msg and '*NÃO*: 280 votos' in msg

def test_destaque():
    v = {'id': '3', 'proposicaoObjeto': 'PL 6155/2026', 'aprovacao': 0,
         'descricao': 'Rejeitada a Emenda nº 5. Sim: 100; não: 300; total: 400.'}
    tipo, msg, _ = rv.montar_resultado(v, busca)
    assert msg.startswith('❌ *Rejeitada a Emenda nº 5* — *PL 6155/2026*')
    assert '*NÃO*: 300 votos' in msg

def test_procurar(tmp_path, monkeypatch):
    import avisos_infoleg as av
    from datetime import datetime, timedelta
    db = str(tmp_path / 't.db'); gc = lambda: sqlite3.connect(db)
    c = gc()
    c.execute('CREATE TABLE pauta_cache_db (evento_id INTEGER PRIMARY KEY, json_pauta TEXT, last_updated TEXT, last_saved_by TEXT)')
    c.execute('CREATE TABLE notas (item_key TEXT PRIMARY KEY, orientacao TEXT)')
    c.execute('CREATE TABLE resumos_ia (evento_id INTEGER, id_proposicao TEXT, resumo TEXT)')
    c.commit(); c.close()
    av._get_conn, av._use_pg = gc, False
    av._criar_tabelas(); av._enviar_push = lambda *a: None
    rv.init(gc)
    agora = datetime.now(rv._BRT)
    vot = [{'id': '9', 'dataHoraRegistro': agora.strftime('%Y-%m-%dT%H:%M:%S'), 'proposicaoObjeto': 'PL 6155/2026',
            'aprovacao': 1, 'descricao': 'Aprovado o Substitutivo. Sim: 301; não: 120; total: 421.'},
           {'id': '8', 'dataHoraRegistro': (agora - timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%S'),
            'aprovacao': 1, 'descricao': 'Aprovado antigo. Sim: 1; não: 1.'}]
    monkeypatch.setattr(rv, '_eventos', lambda: ['85690'])
    monkeypatch.setattr(rv, 'votacoes_do_evento', lambda ev: vot)
    assert rv.procurar_uma_vez(agora - timedelta(minutes=10)) == 1
    assert rv.procurar_uma_vez(agora - timedelta(minutes=10)) == 0   # não repete
    c = gc()
    rows = c.execute("SELECT titulo, tipo_msg, mensagem FROM infoleg_avisos").fetchall()
    assert rows == [('Resultado da votação nominal', 'aprovado_nominal',
                     '✅ O *Substitutivo ao PL 6155/2026* foi *APROVADO*\n*SIM*: 301 votos\n*NÃO*: 120 votos')]


def test_substitutivo_por_extenso():
    v = {'id': '5', 'proposicaoObjeto': '', 'aprovacao': 1,
         'descricao': 'Aprovado o Substitutivo ao Projeto de Lei nº 6.155, de 2026, adotado pelo relator da Comissão de '
                      'Comunicação, ressalvados os destaques. Sim: 361; Não: 122; Abstenção: 2; Total: 485.'}
    tipo, msg, _ = rv.montar_resultado(v, busca)
    assert tipo == 'aprovado_nominal'
    assert msg == ('✅ O *Substitutivo ao PL 6155/2026* foi *APROVADO*\n*SIM*: 361 votos\n*NÃO*: 122 votos'
                   '\n*Abstenção*: 2 votos')

def test_extrair_extenso():
    from mensagem_aviso import extrair_proposicoes
    assert extrair_proposicoes('Projeto de Lei Complementar nº 131, de 2026 e PL 1/2025') == [('PLP', '131', '2026'), ('PL', '1', '2025')]
    assert extrair_proposicoes('Medida Provisória nº 1.300/2025') == [('MPV', '1300', '2025')]
