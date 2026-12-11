from unittest import mock
import scraper_camara as s

HTML = '''<html><body>
<h2 class="info-reveal__title">Propostas em análise</h2>
<div class="info-reveal__content"><ul class="l-pauta__lista"><li class="l-pauta__item">
<p><a class="item-pauta__proposicao" href="/proposicoesWeb/fichadetramitacao?idProposicao=2122962">PEC 287/2016</a> Reforma</p></li></ul></div>
<h2 class="info-reveal__title">Propostas analisadas1</h2>
<button class="info-reveal__toggle-button" data-target="#a1"></button>
<div id="a1"><ul class="l-pauta__lista"><li class="l-pauta__item"><p><a class="item-pauta__proposicao" href="x?idProposicao=111">PL 1/2020</a> e</p></li></ul></div>
<h2 class="info-reveal__title">Propostas previstas1</h2>
<button class="info-reveal__toggle-button" data-target="#p1"></button>
<div id="p1"><ul class="l-pauta__lista"><li class="l-pauta__item"><p><a class="item-pauta__proposicao" href="x?idProposicao=222">PL 2/2020</a> e</p></li></ul></div>
</body></html>'''

VAZIO = {"autores": "", "relator": "", "situacao": "", "ementa": "", "urlInteiroTeor": "", "tem_mais_autores": False}


def test_secao_em_analise_sem_toggle_nao_some():
    r = mock.Mock(text=HTML)
    r.raise_for_status = lambda: None
    with mock.patch.object(s.requests, "get", return_value=r), \
         mock.patch.object(s, "obter_detalhes_proposicao", return_value=VAZIO):
        itens = s.obter_itens_pauta(1)
    por_cod = {i["codigo"]: i["secao"] for i in itens}
    assert por_cod == {
        "PEC 287/2016": "Proposta em Análise",
        "PL 1/2020": "Proposta Analisada",
        "PL 2/2020": "Proposta Prevista",
    }


HTML_SEM_LISTA = '''<html><body>
<h2 class="info-reveal__title">Propostas em análise</h2>
<div class="l-em-analise"><div class="card"><a href="/proposicoesWeb/fichadetramitacao?idProposicao=2122962">PEC 287-A/2016</a>
<a href="/proposicoesWeb/fichadetramitacao?idProposicao=2122962">Ficha de tramitação</a></div></div>
<h2 class="info-reveal__title">Propostas previstas1</h2>
<button class="info-reveal__toggle-button" data-target="#p1"></button>
<div id="p1"><ul class="l-pauta__lista"><li class="l-pauta__item"><p><a class="item-pauta__proposicao" href="x?idProposicao=222">PL 2/2020</a> e</p></li></ul></div>
</body></html>'''


def test_secao_em_analise_sem_lista_padrao():
    r = mock.Mock(text=HTML_SEM_LISTA)
    r.raise_for_status = lambda: None
    with mock.patch.object(s.requests, "get", return_value=r), \
         mock.patch.object(s, "obter_detalhes_proposicao", return_value=VAZIO):
        itens = s.obter_itens_pauta(1)
    assert [(i["codigo"], i["id_principal"], i["secao"]) for i in itens] == [
        ("PEC 287/2016", "2122962", "Proposta em Análise"),
        ("PL 2/2020", "222", "Proposta Prevista"),
    ]
