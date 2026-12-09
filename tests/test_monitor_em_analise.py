import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from monitor_em_analise import extrair_em_analise

LI = '''<li class="l-pauta__item"><p><a class="item-pauta__proposicao" href="https://www.camara.leg.br/proposicoesWeb/fichadetramitacao?idProposicao=2560000">PL 5478/2025</a>
 - Institui a Política Nacional de Diagnóstico Laboratorial (PNDL), estabelece diretrizes para sua implementação no Sistema Único de Saúde (SUS) e dá outras providências.</p>
 <div class="info-pauta"><ul><li><strong>Autor:</strong> Pedro Westphalen (PP-RS)</li><li><strong>Relator:</strong> Dr. Ismael Alexandrino (PSD-GO)</li></ul></div></li>'''

PREVISTAS = '''<h2 class="info-reveal__title">Propostas previstas 2</h2>
<button class="info-reveal__toggle-button" data-target="#prev">abrir</button>
<div id="prev" class="collapse"><ul class="l-pauta__lista">
<li class="l-pauta__item"><p><a class="item-pauta__proposicao" href="#">PL 6461/2019</a> - Institui o Estatuto do Aprendiz</p></li>
<li class="l-pauta__item"><p><a class="item-pauta__proposicao" href="#">PL 5478/2025</a> - Institui a PNDL</p></li>
</ul></div>'''

def _confere(itens):
    assert [i['projeto'] for i in itens] == ['PL 5478/2025']
    it = itens[0]
    assert it['ementa'].startswith('Institui a Política Nacional de Diagnóstico Laboratorial')
    assert it['ementa'].endswith('outras providências.')
    assert it['autor'] == 'Pedro Westphalen (PP-RS)'
    assert it['relator'] == 'Dr. Ismael Alexandrino (PSD-GO)'

def test_bloco_aberto():
    html = f'<main><div class="info-reveal"><h2 class="info-reveal__title">Propostas em análise</h2><ul class="l-pauta__lista">{LI}</ul></div>{PREVISTAS}</main>'
    _confere(extrair_em_analise(html))

def test_bloco_recolhivel():
    html = (f'<h2 class="info-reveal__title">Propostas em análise 1</h2><button class="info-reveal__toggle-button" '
            f'data-target="#an">abrir</button><div id="an"><ul class="l-pauta__lista">{LI}</ul></div>{PREVISTAS}')
    _confere(extrair_em_analise(html))

def test_sem_bloco():
    assert extrair_em_analise(f'<main>{PREVISTAS}</main>') == []


def test_fluxo_completo(tmp_path):
    import json, sqlite3
    import avisos_infoleg as av
    import monitor_em_analise as mon
    db = str(tmp_path / 't.db')
    def get_conn(): return sqlite3.connect(db)
    c = get_conn()
    c.execute('CREATE TABLE pauta_cache_db (evento_id INTEGER PRIMARY KEY, json_pauta TEXT, last_updated TEXT, last_saved_by TEXT)')
    c.execute('CREATE TABLE notas (item_key TEXT PRIMARY KEY, orientacao TEXT)')
    c.execute('CREATE TABLE resumos_ia (evento_id INTEGER, id_proposicao TEXT, resumo TEXT)')
    itens = [{'ordem': '31', 'id_principal': 99, 'projeto': 'PL 5478/2025', 'projeto_original': 'PL 5478/2025',
              'ementa': 'Institui a PNDL (ementa da pauta).', 'autor': 'Pedro Westphalen', 'relator': ''}]
    c.execute("INSERT INTO pauta_cache_db VALUES (85690, ?, '2026-12-09 10:00:00', NULL)", (json.dumps(itens),))
    c.execute("INSERT INTO resumos_ia VALUES (85690, '99', 'Cria a política de exames laboratoriais')")
    c.commit(); c.close()
    av._get_conn, av._use_pg = get_conn, False
    av._criar_tabelas()
    av._enviar_push = lambda *a: None
    mon._get_conn, mon._use_pg = get_conn, False
    mon._eventos_ativos = lambda: ['85690']
    html = f'<h2 class="info-reveal__title">Propostas em análise</h2><ul>{LI}</ul>'
    mon.ler_evento = lambda ev, timeout=12: extrair_em_analise(html)
    mon.verificar_uma_vez()   # Ordem do Dia ainda não iniciada: não lê nada
    c = get_conn()
    assert c.execute('SELECT COUNT(*) FROM infoleg_avisos').fetchone()[0] == 0
    av.registrar_aviso('Infoleg', 'Iniciada a Ordem do Dia')
    mon.verificar_uma_vez()
    mon.verificar_uma_vez()   # segunda leitura não repete o anúncio
    rows = c.execute("SELECT titulo, texto, tipo_msg, mensagem FROM infoleg_avisos WHERE titulo != 'Infoleg'").fetchall()
    assert len(rows) == 1
    tit, txt, tipo, msg = rows[0]
    assert tit == 'Em análise no Plenário' and txt.startswith('PL 5478/2025 — Institui')
    assert tipo == 'apresentacao'
    assert msg.startswith('🔵 Em apreciação:\n\n* *PL 5478/2025 — Cria a política de exames laboratoriais*')
    assert '*Ementa:* _Institui a PNDL (ementa da pauta)._' in msg
    assert '*Relator:* Dr. Ismael Alexandrino (PSD-GO)' in msg   # completado pela página
    print(msg)

    # Encerrada a Ordem do Dia: para de ler a página
    av.registrar_aviso('Infoleg', 'Encerrada a Ordem do Dia')
    lidas = []
    mon.ler_evento = lambda ev, timeout=12: lidas.append(ev) or []
    mon.verificar_uma_vez()
    assert lidas == [] and mon.estado()['ordem_do_dia_aberta'] is False
