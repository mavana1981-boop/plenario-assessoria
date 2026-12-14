import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ordenar_pdf  # noqa: E402

TEXTO = """CÂMARA DOS DEPUTADOS
ORDEM DO DIA
MATÉRIA SOBRE A MESA
1. Redação Final ao Projeto de Lei nº 8.754, de 2017, da Sra. Bruna Furlan,
que dispõe sobre o uso do emblema.
2. Requerimento nº 4.572, de 2026, dos Srs. Líderes, que requer regime de
urgência para apreciação da Mensagem nº 878, de 2026.
URGÊNCIA
(Art. 155 do Regimento Interno)
Discussão
3
PROJETO DE LEI Nº 6.461-D, DE 2019
(DO SR. ANDRÉ DE PAULA E OUTROS)
Discussão, em turno único, do Projeto de Lei nº 6.461-C, de 2019.
4
MENSAGEM Nº 878, DE 2026
(DO PODER EXECUTIVO)
5
PROJETO DE LEI COMPLEMENTAR Nº 226, DE 2025
AVISOS
1. CONTRA APRECIAÇÃO CONCLUSIVA DE COMISSÃO - ART. 24, II, DO RICD
Nº 2272/2015 (Carlos Manato)
"""


def test_extrai_itens_na_ordem_e_para_em_avisos():
    itens = ordenar_pdf.extrair_itens_texto(TEXTO)
    assert [i['num'] for i in itens] == [1, 2, 3, 4, 5]
    assert [i['codigo'] for i in itens] == [
        'PL8754/2017', 'REQ4572/2026', 'PL6461/2019', 'MSC878/2026', 'PLP226/2025']
    assert itens[0]['rotulo'].endswith('(Redação Final)')


def test_casa_com_pauta_e_aponta_divergencias():
    cache = [
        {'id_principal': 50, 'projeto': 'PLP 226/2025'},
        {'id_principal': 10, 'projeto': 'PL 6461/2019 ao ...', 'projeto_original': 'PL 6461/2019'},
        {'id_principal': 20, 'projeto': 'MSG 878/2026'},           # sigla diferente: casa por nº/ano
        {'id_principal': 30, 'projeto_original': 'REQ 4.572/2026'},
        {'id_principal': 99, 'projeto': 'PL 1/2020'},               # não está no PDF
        {'id_principal': 77, 'projeto': 'PL 8754/2017', 'eh_extra_pauta': True},  # extra pauta ignorado
    ]
    res = ordenar_pdf.casar_com_pauta(ordenar_pdf.extrair_itens_texto(TEXTO), cache)
    assert res['ordem_ids'] == ['30', '10', '20', '50', '99']
    assert [f['num'] for f in res['faltando_no_app']] == [1]
    assert [f['id'] for f in res['fora_do_pdf']] == ['99']
