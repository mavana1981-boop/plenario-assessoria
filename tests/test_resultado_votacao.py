import sys, os, json, sqlite3
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import resultado_votacao as rv
rv.detalhe_votacao = lambda vid: {}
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
    monkeypatch.setattr(rv, 'disparar', lambda *a: None)
    agora = datetime.now(rv._BRT)
    av.registrar_aviso('Infoleg', 'Plenário: Votação nominal encerrada - SUBSTITUTIVO OFERECIDO PELO RELATOR')
    vot = [{'id': '9', 'dataHoraRegistro': agora.strftime('%Y-%m-%dT%H:%M:%S'), 'proposicaoObjeto': 'PL 6155/2026',
            'aprovacao': 1, 'descricao': 'Aprovado o Substitutivo. Sim: 301; não: 120; total: 421.'},
           {'id': '8', 'dataHoraRegistro': (agora - timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%S'),
            'aprovacao': 1, 'descricao': 'Aprovado antigo. Sim: 1; não: 1.'}]
    monkeypatch.setattr(rv, '_eventos', lambda: ['85690'])
    monkeypatch.setattr(rv, 'votacoes_do_evento', lambda ev: vot)
    assert rv.procurar_uma_vez(agora - timedelta(minutes=10)) == 1
    assert rv.procurar_uma_vez(agora - timedelta(minutes=10)) == 0   # não repete
    c = gc()
    rows = c.execute("SELECT titulo, tipo_msg, mensagem FROM infoleg_avisos WHERE titulo LIKE 'Resultado%'").fetchall()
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


def _db(tmp_path):
    import avisos_infoleg as av
    db = str(tmp_path / 't.db'); gc = lambda: sqlite3.connect(db)
    c = gc()
    c.execute('CREATE TABLE pauta_cache_db (evento_id INTEGER PRIMARY KEY, json_pauta TEXT, last_updated TEXT, last_saved_by TEXT)')
    c.execute('CREATE TABLE notas (item_key TEXT PRIMARY KEY, orientacao TEXT)')
    c.execute('CREATE TABLE resumos_ia (evento_id INTEGER, id_proposicao TEXT, resumo TEXT)')
    c.commit(); c.close()
    av._get_conn, av._use_pg = gc, False
    av._criar_tabelas(); av._enviar_push = lambda *a: None
    rv.init(gc)
    rv.disparar = lambda *a: None
    return av, gc


def test_sem_anuncio_eh_simbolica(tmp_path, monkeypatch):
    """Votação sem anúncio de nominal no Infoleg (e sem placar na API) é simbólica."""
    from datetime import datetime, timedelta
    av, gc = _db(tmp_path)
    agora = datetime.now(rv._BRT)
    av.registrar_aviso('Infoleg', 'Plenário: Votação nominal encerrada - SUBSTITUTIVO')
    h = lambda s: (agora + timedelta(seconds=s)).strftime('%Y-%m-%dT%H:%M:%S')
    vot = [{'id': '20', 'dataHoraRegistro': h(0), 'aprovacao': 1,
            'descricao': 'Aprovado o Substitutivo ao Projeto de Lei nº 6.155, de 2026. Sim: 361; Não: 122; Total: 485.'},
           {'id': '21', 'dataHoraRegistro': h(1), 'aprovacao': 0, 'proposicaoObjeto': 'PL 6155/2026',
            'descricao': 'Rejeitadas as Emendas ao Substitutivo.'},
           {'id': '22', 'dataHoraRegistro': h(2), 'aprovacao': 0, 'proposicaoObjeto': 'PL 6155/2026',
            'descricao': 'Rejeitada a Emenda nº 11.'}]
    monkeypatch.setattr(rv, '_eventos', lambda: ['1'])
    monkeypatch.setattr(rv, 'votacoes_do_evento', lambda ev: vot)
    monkeypatch.setattr(rv, 'contar_votos', lambda vid: (_ for _ in ()).throw(AssertionError('não conta simbólica')))
    assert rv.procurar_uma_vez(agora - timedelta(minutes=10)) == 1
    rows = gc().execute("SELECT titulo, tipo_msg, mensagem FROM infoleg_avisos WHERE titulo LIKE 'Resultado%' ORDER BY id").fetchall()
    assert rows[0][0] == 'Resultado da votação nominal'
    assert rows[1] == ('Resultado da votação simbólica', 'rejeitado_simbolico',
                       '❌ *Rejeitadas as Emendas ao Substitutivo* — *PL 6155/2026*\n_Votação simbólica_')
    assert rows[2][0] == 'Resultado da votação simbólica' and 'SIM' not in rows[2][2]


def test_anuncio_vale_para_uma_votacao(tmp_path, monkeypatch):
    """O anúncio de início e o "encerrada" da mesma votação contam uma vez só; sem placar, vale o anúncio."""
    from datetime import datetime, timedelta
    av, gc = _db(tmp_path)
    agora = datetime.now(rv._BRT)
    av.registrar_aviso('Infoleg', 'Plenário: Em votação nominal a Emenda nº 3')
    av.registrar_aviso('Infoleg', 'Plenário: Votação nominal encerrada às 22:20')
    h = lambda s: (agora + timedelta(seconds=s)).strftime('%Y-%m-%dT%H:%M:%S')
    vot = [{'id': '30', 'dataHoraRegistro': h(0), 'aprovacao': 0, 'descricao': 'Rejeitada a Emenda nº 3.'},
           {'id': '31', 'dataHoraRegistro': h(5), 'aprovacao': 0, 'descricao': 'Rejeitada a Emenda nº 4.'}]
    monkeypatch.setattr(rv, '_eventos', lambda: ['1'])
    monkeypatch.setattr(rv, 'votacoes_do_evento', lambda ev: vot)
    monkeypatch.setattr(rv, 'contar_votos', lambda vid: {'sim': '100', 'nao': '300', 'abs': ''})
    assert rv.procurar_uma_vez(agora - timedelta(minutes=10)) == 1
    rows = gc().execute("SELECT titulo, mensagem FROM infoleg_avisos WHERE titulo LIKE 'Resultado%' ORDER BY id").fetchall()
    assert rows[0][0] == 'Resultado da votação nominal' and '*NÃO*: 300 votos' in rows[0][1]
    assert rows[1][0] == 'Resultado da votação simbólica'


def test_simbolica_mensagens():
    v = {'id': '1', 'aprovacao': 1, 'descricao': 'Aprovado o Substitutivo ao Projeto de Lei nº 6.155, de 2026.'}
    tipo, msg, _ = rv.montar_resultado(v, busca, nominal=False)
    assert tipo == 'aprovado_simbolico' and 'APROVADO SIMBOLICAMENTE' in msg and 'SIM*' not in msg
    v = {'id': '2', 'proposicaoObjeto': 'REQ 1/2026 => PL 6147/2026', 'aprovacao': 0,
         'descricao': 'Rejeitado o Requerimento de Urgência.'}
    tipo, msg, _ = rv.montar_resultado(v, None, nominal=False)
    assert tipo == 'resultado_req' and msg.endswith('foi *REJEITADO SIMBOLICAMENTE*')


def test_corrigir_antigos(tmp_path):
    av, gc = _db(tmp_path)
    av.registrar_aviso(rv.TITULO, 'Rejeitada a Emenda nº 31.', mensagem_pronta=('rejeitado_nominal', 'x'))
    av.registrar_aviso(rv.TITULO, 'Aprovado o Substitutivo. Sim: 1; Não: 2.', mensagem_pronta=('aprovado_nominal', 'y'))
    rv.corrigir_antigos()
    rows = gc().execute('SELECT titulo, mensagem FROM infoleg_avisos ORDER BY id').fetchall()
    assert rows[0] == (rv.TITULO_SIMB, '❌ *Rejeitada a Emenda nº 31* — *_____*\n_Votação simbólica_'.replace(' — *_____*', ''))
    assert rows[1] == (rv.TITULO, 'y')


def test_destaque_mantido_o_texto():
    v = {'id': '7', 'aprovacao': 0, 'descricao': 'Mantido o texto.'}
    tipo, msg, _ = rv.montar_resultado(v, None, nominal=False, prop_padrao=('PL', '6155', '2026'))
    assert tipo == 'rejeitado_simbolico'
    assert msg == '❌ *Destaque rejeitado — mantido o texto* — *PL 6155/2026*\n_Votação simbólica_'
    tipo, msg, _ = rv.montar_resultado({'id': '', 'aprovacao': None, 'descricao': 'Mantido o texto. Sim: 200; Não: 250.'}, None)
    assert msg.startswith('❌ *Destaque rejeitado — mantido o texto*') and '*SIM*: 200 votos' in msg


def test_inicio_de_votacao_ja_encerrada_nao_vale(tmp_path, monkeypatch):
    """Anúncio de uma nominal que já terminou (início + encerrada 30 min antes) não serve para a votação seguinte."""
    from datetime import datetime, timedelta
    av, gc = _db(tmp_path)
    agora = datetime.now(rv._BRT)
    c = gc()
    for dt, txt in ((-35, 'Plenário: Em votação nominal o Substitutivo'), (-30, 'Plenário: Votação nominal encerrada')):
        c.execute('INSERT INTO infoleg_avisos (recebido_em, titulo, texto, hash) VALUES (?, ?, ?, ?)',
                  ((agora + timedelta(minutes=dt)).strftime('%Y-%m-%d %H:%M:%S'), 'Infoleg', txt, txt))
    c.commit(); c.close()
    h = lambda m: (agora + timedelta(minutes=m)).strftime('%Y-%m-%dT%H:%M:%S')
    vot = [{'id': '40', 'dataHoraRegistro': h(-30), 'aprovacao': 1, 'proposicaoObjeto': 'PL 6155/2026',
            'descricao': 'Aprovado o Substitutivo. Sim: 361; Não: 122.'},
           {'id': '41', 'dataHoraRegistro': h(0), 'aprovacao': 0, 'descricao': 'Mantido o texto.'},
           {'id': '42', 'dataHoraRegistro': h(0), 'aprovacao': 0, 'descricao': 'Mantido o texto.'}]
    monkeypatch.setattr(rv, '_eventos', lambda: ['1'])
    monkeypatch.setattr(rv, 'votacoes_do_evento', lambda ev: vot)
    assert rv.procurar_uma_vez(agora - timedelta(hours=1)) == 1
    rows = gc().execute("SELECT titulo, mensagem FROM infoleg_avisos WHERE titulo LIKE 'Resultado%' ORDER BY id").fetchall()
    assert [r[0] for r in rows] == [rv.TITULO, rv.TITULO_SIMB, rv.TITULO_SIMB]
    assert rows[1][1] == '❌ *Destaque rejeitado — mantido o texto* — *PL 6155/2026*\n_Votação simbólica_'


ABERT = ('Votação do DTQ 7 (Fdr PSOL-REDE): Destaque para Votação em Separado do Capítulo II do Substitutivo, '
         'apresentado ao PL 6155/2026. (161, I)')

def test_destaque_numero_partido():
    assert rv.destaque(ABERT) == ('7', 'Federação PSOL-REDE', 'DVS do Capítulo II do Substitutivo')
    assert rv.destaque('Votação do DTQ 5 (PL): Destaque de Emenda n. 31. (161, II)') == ('5', 'PL', 'Emenda n. 31')
    assert rv.destaque('Votação do Substitutivo') is None
    v = {'id': '', 'aprovacao': None, 'descricao': 'Mantido o texto.', 'descUltimaAberturaVotacao': ABERT,
         'proposicoesAfetadas': [{'siglaTipo': 'PL', 'numero': 6155, 'ano': 2026}]}
    tipo, msg, texto = rv.montar_resultado(v, None, nominal=False)
    assert msg == ('❌ *Destaque nº 7 (Federação PSOL-REDE) rejeitado — mantido o texto* — *PL 6155/2026*\n'
                   '_DVS do Capítulo II do Substitutivo_\n_Votação simbólica_')
    # regerar a partir do texto gravado dá a mesma mensagem
    assert rv.montar_resultado(rv.v_do_texto(texto), None, nominal=False, prop_padrao=('PL', '6155', '2026'))[1] == msg
    v = {'id': '', 'aprovacao': 0, 'descricao': 'Rejeitada a Emenda nº 31.',
         'descUltimaAberturaVotacao': 'Votação do DTQ 5 (PL): Destaque de Emenda n. 31. (161, II)'}
    msg = rv.montar_resultado(v, busca, nominal=False, prop_padrao=('PL', '6155', '2026'))[1]
    assert msg == '❌ *Rejeitada a Emenda nº 31* — *PL 6155/2026*\n_Destaque nº 5 (PL)_\n_Votação simbólica_'


def test_texto_longo_preserva_destaque():
    longo = 'Mantido o texto. ' + 'x' * 900
    v = {'id': '', 'aprovacao': None, 'descricao': longo, 'descUltimaAberturaVotacao': ABERT,
         'proposicoesAfetadas': [{'siglaTipo': 'PL', 'numero': 6155, 'ano': 2026}]}
    _, msg, texto = rv.montar_resultado(v, None, nominal=False)
    t = rv.cortar_texto(texto)
    assert len(t) <= 600
    msg2 = rv.montar_resultado(rv.v_do_texto(t), None, nominal=False, prop_padrao=('PL', '6155', '2026'))[1]
    assert 'Destaque nº 7 (Federação PSOL-REDE)' in msg2
    # texto antigo cortado no meio da abertura ainda dá número e partido
    velho = texto[:texto.index('[') + 40]
    assert rv.destaque(rv.v_do_texto(velho)['descUltimaAberturaVotacao'])[:2] == ('7', 'Federação PSOL-REDE')
    assert rv.destaque('Votação do Destaque nº 9 (PT): Emenda 3') [:2] == ('9', 'PT')
