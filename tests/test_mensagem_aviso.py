import json, sqlite3, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from mensagem_aviso import gerar_mensagem, classificar, extrair_proposicoes

ITEM = {'projeto': 'PL 1234/2025', 'ementa': '<b>Dispõe</b> sobre X.', 'autor': 'Dep. Fulano',
        'relator': 'Dep. Beltrano', 'orientacao': 'não', 'resumo': 'Cria o programa X'}

def busca(sigla, num, ano, ordem):
    if (num, ano) == ('1234', '2025') or ordem == '3':
        return dict(ITEM)
    return None

def test_extrair():
    assert extrair_proposicoes('PL nº 1.234/2025 e REQ 55/25') == [('PL', '1234', '2025'), ('REQ', '55', '2025')]

def test_iniciada_encerrada():
    assert gerar_mensagem('Plenário', 'Iniciada a Ordem do Dia')[0] == 'iniciada'
    assert gerar_mensagem('Plenário', 'Encerrada a Ordem do Dia')[0] == 'encerrada_ordem'
    assert gerar_mensagem('Plenário', 'Encerrada a sessão deliberativa')[0] == 'encerrada_sessao'

def test_votacao_com_proposicao():
    tipo, msg = gerar_mensagem('Infoleg', 'Votação nominal do PL 1234/2025 - substitutivo', busca)
    assert tipo == 'votacao'
    assert '_Substitutivo_ - PL 1234/2025' in msg and '*Cria o programa X*' in msg
    assert '*OPOSIÇÃO ORIENTA: NÃO*' in msg

def test_votacao_sem_proposicao_fica_em_branco():
    tipo, msg = gerar_mensagem('Infoleg', 'Plenário: votação nominal em andamento', busca)
    assert tipo == 'votacao'
    assert msg == ('‼ *ATENÇÃO* ‼\n\n*VOTAÇÃO NOMINAL EM PLENÁRIO AGORA*\n\n_____ - _____\n\n*_____*'
                   '\n\n*OPOSIÇÃO ORIENTA: A DEFINIR*')
    assert gerar_mensagem('Infoleg', 'Aprovado simbolicamente o projeto')[1] == \
        '✅ O *_____* foi *APROVADO SIMBOLICAMENTE*'
    assert '*SIM*: _____ votos' in gerar_mensagem('Infoleg', 'Rejeitado o requerimento de urgência')[1]

def test_aprovado_simbolico_e_nominal():
    assert gerar_mensagem('Infoleg', 'Aprovado o PL 1234/2025', busca)[1] == \
        '✅ O *PL 1234/2025* — *Cria o programa X* foi *APROVADO SIMBOLICAMENTE*'
    tipo, msg = gerar_mensagem('Infoleg', 'Aprovado o PL 9/2024. Sim: 300; Não: 120; Abst: 2', busca)
    assert tipo == 'aprovado_nominal' and '*PL 9/2024*' in msg and '*SIM*: 300' in msg and '*Abstenção*: 2' in msg

def test_requerimento():
    tipo, msg = gerar_mensagem('Infoleg', 'Aprovado o requerimento de urgência (REQ 55/2025) para o PL 1234/2025', busca)
    assert tipo == 'resultado_req'
    assert msg == '✅ O Requerimento de *Urgência* do *PL 1234/2025* foi *APROVADO SIMBOLICAMENTE*'

def test_apresentacao_item():
    tipo, msg = gerar_mensagem('Infoleg', 'Em discussão o item 3 da pauta', busca)
    assert tipo == 'apresentacao' and 'Ementa:* _*Dispõe* sobre X._' in msg and '*Relator:* Dep. Beltrano' in msg

def test_emenda_isolada_e_desconhecido():
    assert gerar_mensagem('Infoleg', 'Aprovada a emenda 3 ao PL 1234/2025', busca) == (None, '')
    assert gerar_mensagem('Infoleg', 'Bom dia, deputados', busca) == (None, '')

def test_integracao_banco(tmp_path):
    import importlib, flask
    db = str(tmp_path / 't.db')
    def get_conn(): return sqlite3.connect(db)
    c = get_conn()
    c.execute('CREATE TABLE pauta_cache_db (evento_id INTEGER PRIMARY KEY, json_pauta TEXT, last_updated TEXT, last_saved_by TEXT)')
    c.execute('CREATE TABLE notas (item_key TEXT PRIMARY KEY, orientacao TEXT)')
    c.execute('CREATE TABLE resumos_ia (evento_id INTEGER, id_proposicao TEXT, resumo TEXT)')
    import avisos_infoleg as av
    hoje = av._agora().strftime('%Y-%m-%d')
    itens = [{'ordem': '1', 'id_principal': 77, 'projeto': 'REQ 55/2025 ao PL 1234/2025',
              'projeto_original': 'REQ 55/2025', 'ementa': 'Urgência', 'autor': 'A', 'relator': ''},
             {'ordem': '2', 'id_principal': 88, 'projeto': 'PL 1234/2025', 'projeto_original': 'PL 1234/2025',
              'ementa': 'Dispõe sobre X.', 'autor': 'Dep. Fulano', 'relator': 'Dep. Beltrano'}]
    c.execute('INSERT INTO pauta_cache_db VALUES (1, ?, ?, NULL)', (json.dumps(itens), hoje + ' 10:00:00'))
    c.execute("INSERT INTO notas VALUES ('PROP_88', 'SIM')")
    c.execute("INSERT INTO resumos_ia VALUES (1, '88', 'Cria o programa X')")
    c.commit(); c.close()
    av._get_conn, av._use_pg = get_conn, False
    av._criar_tabelas()
    av._enviar_push = lambda *a: None
    aid = av.registrar_aviso('Infoleg', 'Votação nominal do PL 1234/2025 - mérito')
    c = get_conn()
    tipo, msg = c.execute('SELECT tipo_msg, mensagem FROM infoleg_avisos WHERE id=?', (aid,)).fetchone()
    assert tipo == 'votacao' and '_Mérito_ - PL 1234/2025' in msg and 'ORIENTA: SIM' in msg and 'Cria o programa X' in msg
    c.execute("INSERT INTO infoleg_avisos (recebido_em, titulo, texto, hash) VALUES (?, 'Infoleg', 'Encerrada a sessão', 'x')", (hoje + ' 11:00:00',))
    c.commit(); c.close()
    av._preencher_antigos()
    c = get_conn()
    assert c.execute("SELECT tipo_msg FROM infoleg_avisos WHERE hash='x'").fetchone()[0] == 'encerrada_sessao'

def test_abertura_do_painel_nao_e_votacao():
    assert gerar_mensagem('Infoleg', 'Plenário: Abertura do painel às 08:00 - EXTRAORDINÁRIA Nº 196 - 04/12/2026') == (None, '')


def test_votacao_destaque_com_numero_e_partido():
    item = dict(ITEM, id_principal='999')
    def busca_item(sigla, num, ano, ordem):
        return dict(item) if (num, ano) == ('1234', '2025') else None
    def busca_dtq(idp):
        assert idp == '999'
        return [{'numero': 'DTQ 3', 'autoria': 'PT', 'descricao': 'Emenda 2'},
                {'numero': 'DTQ 4', 'autoria': 'Fdr PSOL-REDE', 'descricao': 'DVS do art. 5º do substitutivo'}]
    tipo, msg = gerar_mensagem('Infoleg', 'Votação nominal do destaque nº 4 ao PL 1234/2025', busca_item, busca_dtq)
    assert tipo == 'votacao'
    assert '_DTQ 4 (Federação PSOL-REDE)_ - PL 1234/2025\nDVS do art. 5º do substitutivo' in msg
    # partido já no texto do Infoleg
    tipo, msg = gerar_mensagem('Infoleg', 'Votação nominal do DTQ 7 (PL) - PL 1234/2025', busca_item, lambda i: [])
    assert '_DTQ 7 (PL)_ - PL 1234/2025' in msg


def test_votacao_nominal_dtq_com_partido_e_objeto_no_aviso():
    t = ('Plenário: Votação nominal iniciada às 11:24 - DTQ 14 - BLOCO UNIÃO - '
         'PARTE FINAL DO § 10 DO ARTIGO 17 DA CONSTITUIÇÃO FEDERAL')
    tipo, msg = gerar_mensagem('Infoleg', t, prop_padrao=('PEC', '9', '2026'))
    assert tipo == 'votacao'
    assert '_DTQ 14 (BLOCO UNIÃO)_ - PEC 9/2026' in msg
    assert 'PARTE FINAL DO § 10 DO ARTIGO 17 DA CONSTITUIÇÃO FEDERAL' in msg


def test_votacao_nominal_de_urgencia_sem_a_palavra_requerimento():
    tipo, msg = gerar_mensagem(
        'Infoleg', 'Plenário: Votação nominal iniciada às 13:52 - URGÊNCIA PARA APRECIAÇÃO DO PL 2338/2023')
    assert tipo == 'votacao'
    assert '_Requerimento de Urgência_ - PL 2338/2023' in msg


def test_resultado_de_urgencia_sem_a_palavra_requerimento():
    tipo, _ = gerar_mensagem('Infoleg', 'Aprovada a urgência para apreciação do PL 2338/2023')
    assert tipo == 'resultado_req'


def test_dtq_sem_proposicao_nao_usa_materia_antiga():
    """16/12: "DTQ 3 - NOVO - PREFERÊNCIA PARA O TEXTO ORIGINAL" saiu com o PL 1381/2026 (dia do Ceará),
    citado num aviso anterior, em vez da matéria em votação."""
    t = 'Plenário: Votação nominal iniciada às 21:39 - DTQ 3 - NOVO - PREFERÊNCIA PARA O TEXTO ORIGINAL'
    itens = {('PL', '1381', '2026'): {'projeto': 'PL 1381/2026', 'id_principal': '111', 'ementa': 'Dia do Ceará'},
             ('PLP', '50', '2026'): {'projeto': 'PLP 50/2026', 'id_principal': '222', 'ementa': 'Outra matéria'}}
    dtqs = {'111': [], '222': [{'numero': 'DTQ 3', 'autoria': 'NOVO', 'descricao': 'Preferência para o texto original'}]}
    busca = lambda s, n, a, o: itens.get((s, n, a))
    cands = [('PL', '1381', '2026'), ('PLP', '50', '2026')]
    tipo, msg = gerar_mensagem('Infoleg', t, busca, lambda i: dtqs[i], prop_padrao=cands)
    assert '_DTQ 3 (NOVO)_ - PLP 50/2026' in msg and '1381' not in msg
    # nenhuma candidata tem o DTQ → proposição em branco, nunca a errada
    tipo, msg = gerar_mensagem('Infoleg', t, busca, lambda i: [], prop_padrao=cands)
    assert '_DTQ 3 (NOVO)_ - _____' in msg and '1381' not in msg and 'Ceará' not in msg
    # DTQ 3 de outro partido na matéria antiga não vale
    dtqs2 = {'111': [{'numero': 'DTQ 3', 'autoria': 'PT', 'descricao': 'Emenda 5'}], '222': dtqs['222']}
    tipo, msg = gerar_mensagem('Infoleg', t, busca, lambda i: dtqs2[i], prop_padrao=cands)
    assert 'PLP 50/2026' in msg
