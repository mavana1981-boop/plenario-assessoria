import requests
from bs4 import BeautifulSoup
import re
import logging
import sys
import time

# -----------------------------------------------------------------------------
# LOGGING
# -----------------------------------------------------------------------------
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

# -----------------------------------------------------------------------------
# DISJUNTOR DA API DE DADOS ABERTOS
# Quando a API falha (timeout, conexão, 5xx), marca como fora por alguns
# minutos e pula as chamadas seguintes, em vez de esperar 8s em cada uma.
# -----------------------------------------------------------------------------
_API_PAUSA_SEG = 120
_api_fora_ate = 0.0


def api_disponivel():
    return time.time() >= _api_fora_ate


def _marcar_api_fora(motivo):
    global _api_fora_ate
    if api_disponivel():
        logger.warning(f"⛔ API de Dados Abertos fora ({motivo}) — pulando chamadas por {_API_PAUSA_SEG}s")
    _api_fora_ate = time.time() + _API_PAUSA_SEG


def _api_get(url, timeout=8):
    """GET na API com disjuntor. Retorna Response ou None se a API estiver fora."""
    if not api_disponivel():
        return None
    try:
        r = requests.get(url, timeout=timeout)
    except (requests.Timeout, requests.ConnectionError) as e:
        _marcar_api_fora(type(e).__name__)
        return None
    if r.status_code >= 500:
        _marcar_api_fora(f"HTTP {r.status_code}")
        return None
    return r


# -----------------------------------------------------------------------------
# FUNÇÃO AUXILIAR PARA DETALHES DE PROPOSIÇÃO
# -----------------------------------------------------------------------------
def obter_detalhes_proposicao(id_prop):
    """Obtém detalhes complementares de uma proposição pela API da Câmara"""
    base = f"https://dadosabertos.camara.leg.br/api/v2/proposicoes/{id_prop}"
    detalhes = {
        "autores": "",
        "relator": "",
        "situacao": "",
        "ementa": "",
        "urlInteiroTeor": "",
        "tem_mais_autores": False
    }
    if not api_disponivel():
        return detalhes
    try:
        r = _api_get(base, timeout=8)
        if r is not None and r.ok:
            j = r.json().get("dados", {})
            detalhes["situacao"] = j.get("statusProposicao", {}).get("descricaoSituacao", "")
            detalhes["ementa"] = j.get("ementa", "")
            detalhes["urlInteiroTeor"] = j.get("urlInteiroTeor", "")

        # Autores
        r_autores = _api_get(base + "/autores", timeout=8)
        if r_autores is not None and r_autores.ok:
            autores_dados = r_autores.json().get("dados", [])
            autores = [f"{a['nome']}" for a in autores_dados if "nome" in a]
            # Limitar a 3 autores, com "e outros" se houver mais
            if len(autores) > 3:
                detalhes["autores"] = ", ".join(autores[:3]) + " e outros."
                detalhes["tem_mais_autores"] = True
            else:
                detalhes["autores"] = ", ".join(autores)
                detalhes["tem_mais_autores"] = False

    except Exception as e:
        logger.warning(f"⚠️ Falha ao obter detalhes da proposição {id_prop}: {e}")

    return detalhes

# -----------------------------------------------------------------------------
# FUNÇÃO AUXILIAR PARA BUSCAR ID DA PROPOSIÇÃO
# -----------------------------------------------------------------------------
def buscar_id_proposicao_por_codigo(codigo):
    """Busca o idProposicao pela API usando siglaTipo, numero e ano extraídos do código"""
    try:
        match = re.match(r"(\w+)\s+(\d+)/(\d+)", codigo.strip())
        if not match:
            logger.warning(f"⚠️ Formato de código inválido: {codigo}")
            return None
        sigla_tipo, numero, ano = match.groups()
        url = f"https://dadosabertos.camara.leg.br/api/v2/proposicoes?siglaTipo={sigla_tipo}&numero={numero}&ano={ano}"
        r = _api_get(url, timeout=8)
        if r is None:
            return None
        if r.ok:
            dados = r.json().get("dados", [])
            if dados:
                return str(dados[0].get("id"))
        logger.warning(f"⚠️ Nenhuma proposição encontrada para {codigo}")
        return None
    except Exception as e:
        logger.warning(f"⚠️ Erro ao buscar idProposicao para {codigo}: {e}")
        return None

def _lista_da_secao(soup, h2, secao_nome):
    """Acha a <ul class="l-pauta__lista"> de uma seção da página do evento.

    Seções recolhíveis têm um botão de toggle apontando para um div de collapse.
    A seção "Propostas em análise" (matéria sendo votada agora) vem aberta e SEM
    esse botão — nesse caso a lista está logo depois do h2, antes do próximo h2.
    """
    # Só vale o botão que está ANTES do próximo título de seção (senão pegaria
    # o botão da seção seguinte)
    botao_toggle = None
    for el in h2.find_all_next():
        if el.name == "h2" and "info-reveal__title" in (el.get("class") or []):
            break
        if el.name == "button" and "info-reveal__toggle-button" in (el.get("class") or []):
            botao_toggle = el
            break
    target_id = botao_toggle.get("data-target") if botao_toggle else None
    if target_id:
        div_collapse = soup.find("div", id=target_id.replace("#", ""))
        if div_collapse:
            ul = div_collapse.find("ul", class_="l-pauta__lista")
            if ul:
                return ul

    # Sem toggle (ou toggle quebrado): procura a lista entre este h2 e o próximo h2 de seção
    logger.info(f"ℹ️ Seção '{secao_nome}' sem toggle — buscando a lista logo após o título")
    for el in h2.find_all_next():
        if el.name == "h2" and "info-reveal__title" in (el.get("class") or []):
            break
        if el.name == "ul" and "l-pauta__lista" in (el.get("class") or []):
            return el
    return None


_RE_CODIGO = re.compile(r'\b([A-Z]{2,5})\s+(?:n[º°.]?\s*)?(\d[\d.]*)(?:-[A-Z])?/(\d{4})\b')


def _links_soltos_da_secao(h2):
    """Links de proposição entre um título de seção e o próximo, em qualquer formato."""
    achados, vistos = [], set()
    for el in h2.find_all_next():
        if el.name == "h2" and "info-reveal__title" in (el.get("class") or []):
            break
        if el.name != "a":
            continue
        href = el.get("href") or ""
        txt = el.get_text(" ", strip=True)
        m = _RE_CODIGO.search(txt)
        if not m:
            continue
        codigo = f"{m.group(1)} {m.group(2).replace('.', '')}/{m.group(3)}"
        chave = re.search(r"idProposicao=(\d+)", href)
        chave = chave.group(1) if chave else codigo
        if chave in vistos:
            continue
        vistos.add(chave)
        achados.append((codigo, href))
    return achados


# -----------------------------------------------------------------------------
# FUNÇÃO PRINCIPAL DE SCRAPING
# -----------------------------------------------------------------------------
def obter_itens_pauta(id_evento):
    """Obtém a lista de proposições da pauta de um evento legislativo pelo site da Câmara"""
    url_evento = f"https://www.camara.leg.br/evento-legislativo/{id_evento}"
    logger.info(f"🌐 Acessando {url_evento} ...")

    try:
        resp = requests.get(url_evento, timeout=10)
        resp.raise_for_status()
    except Exception as e:
        logger.error(f"❌ Falha ao baixar HTML: {e}")
        return []

    html = resp.text
    logger.info(f"📄 HTML baixado ({len(html)} caracteres)")

    soup = BeautifulSoup(html, "html.parser")

    # Buscar todas as seções h2 com classe info-reveal__title
    secoes_h2 = soup.find_all("h2", class_="info-reveal__title")
    logger.info(f"🔍 Seções h2 detectadas: {[h2.get_text(strip=True) for h2 in secoes_h2]}")

    itens = []
    vistos = set()  # Para evitar duplicatas

    # Mapeamento de seções específicas baseadas no texto do h2 e no target do botão de toggle
    for h2 in secoes_h2:
        texto_raw = h2.get_text(strip=True)
        # Limpar números do título
        texto_limpo = re.sub(r'\s*\d+$', '', texto_raw).strip().lower()
        logger.info(f"Processando seção: '{texto_raw}' -> '{texto_limpo}'")

        # Normalizar o nome da seção
        if "em análise" in texto_limpo or "em analise" in texto_limpo:
            # Matéria que está sendo discutida/votada agora no Plenário
            secao_nome = "Proposta em Análise"
        elif "previstas" in texto_limpo:
            secao_nome = "Proposta Prevista"
        elif "não analisadas" in texto_limpo:
            secao_nome = "Proposta Não Analisada"
        elif "analisadas" in texto_limpo:
            secao_nome = "Proposta Analisada"
        else:
            secao_nome = texto_limpo.title()

        ul_lista = _lista_da_secao(soup, h2, secao_nome)
        if not ul_lista:
            # Seção sem lista padrão (ex.: "Propostas em análise"): pega os links
            # de proposição que estiverem entre este título e o próximo
            soltos = _links_soltos_da_secao(h2)
            logger.info(f"Seção '{secao_nome}' sem lista padrão — {len(soltos)} link(s) de proposição: {[c for c, _ in soltos]}")
            for codigo, url in soltos:
                m = re.search(r"idProposicao=(\d+)", url or "")
                id_prop = m.group(1) if m else buscar_id_proposicao_por_codigo(codigo)
                if not id_prop or id_prop in vistos:
                    continue
                vistos.add(id_prop)
                extra = obter_detalhes_proposicao(id_prop)
                itens.append({
                    "id_principal": id_prop,
                    "codigo": codigo,
                    "ementa": extra["ementa"],
                    "autores": extra["autores"],
                    "relator": "Não atribuído",
                    "situacao": extra["situacao"] or "N/D",
                    "urlInteiroTeor": extra["urlInteiroTeor"],
                    "url": url,
                    "secao": secao_nome,
                    "tem_mais_autores": extra["tem_mais_autores"],
                })
            continue

        logger.info(f"Associada seção '{secao_nome}' à lista com {len(ul_lista.find_all('li', class_='l-pauta__item'))} itens.")

        # Processar cada item da lista
        for li in ul_lista.find_all("li", class_="l-pauta__item"):
            try:
                titulo_tag = li.find("a", class_="item-pauta__proposicao")

                # Fallback: itens especiais com código em negrito/strong alinhado à esquerda
                # Ex: <strong>PL 123/2026</strong> sem o padrão item-pauta__proposicao
                if not titulo_tag:
                    # Tenta achar código de proposição em tag strong/b
                    for tag in li.find_all(['strong', 'b', 'a']):
                        txt = tag.get_text(strip=True)
                        # Verifica se parece código de proposição (ex: "PL 123/2026", "MPV 1234/2026")
                        if re.match(r'^[A-Z]{2,5}\s+\d+/\d{4}$', txt):
                            # Cria um objeto simulado com as propriedades necessárias
                            class FakeTag:
                                def __init__(self, text, href=''):
                                    self._text = text
                                    self._href = href
                                def get_text(self, **kw): return self._text
                                def get(self, attr, default=''): return self._href if attr == 'href' else default
                                def find_parent(self, tag): return tag.find_parent(tag) if hasattr(tag, 'find_parent') else None
                            titulo_tag = FakeTag(txt, tag.get('href', '') if tag.name == 'a' else '')
                            logger.info(f"📌 Item especial (negrito/esquerda) detectado: {txt}")
                            break

                if not titulo_tag:
                    # Loga a estrutura do li para diagnóstico
                    logger.warning(f"⚠️ Item sem título de proposição. HTML: {str(li)[:300]}")
                    continue

                codigo = titulo_tag.get_text(strip=True)
                url = titulo_tag.get("href") or ""
                # find_parent só funciona em BeautifulSoup tags reais
                if hasattr(titulo_tag, 'find_parent') and callable(getattr(titulo_tag, 'find_parent', None)):
                    try:
                        ementa_tag = titulo_tag.find_parent("p")
                        ementa_html = ementa_tag.get_text(strip=True) if ementa_tag else ""
                    except Exception:
                        ementa_html = ""
                else:
                    # FakeTag — tenta pegar ementa do li
                    ementa_html = li.get_text(strip=True)

                # Autor e relator
                info = li.find("div", class_="info-pauta")
                autores = ""
                relator = ""

                if info:
                    autor_tag = info.find(string=re.compile("Autor", re.I))
                    if autor_tag and autor_tag.parent:
                        autores = autor_tag.parent.find_next_sibling(string=True) or ""
                        autores = autores.strip(" :") if autores else ""
                    relator_tag = info.find(string=re.compile("Relator", re.I))
                    if relator_tag and relator_tag.parent:
                        relator = relator_tag.parent.find_next_sibling(string=True) or ""
                        relator = relator.strip(" :") if relator else ""

                # ID da proposição
                match = re.search(r"idProposicao=(\d+)", url)
                id_prop = match.group(1) if match else None

                # Fallback: buscar idProposicao via API se não encontrado na URL
                if not id_prop:
                    logger.info(f"🔍 Buscando idProposicao para {codigo} via API...")
                    id_prop = buscar_id_proposicao_por_codigo(codigo)

                if not id_prop:
                    logger.warning(f"⚠️ idProposicao não encontrado para {codigo}. Pulando item.")
                    continue

                # Evitar duplicatas
                if id_prop in vistos:
                    logger.warning(f"⚠️ Proposição {codigo} (id {id_prop}) já processada. Pulando...")
                    continue
                vistos.add(id_prop)

                # Obter detalhes complementares via API
                info_extra = obter_detalhes_proposicao(id_prop)
                if info_extra["autores"]:
                    autores = info_extra["autores"]
                if info_extra["relator"]:
                    relator = info_extra["relator"]
                situacao = info_extra["situacao"]
                ementa_final = info_extra["ementa"] or ementa_html
                url_inteiro_teor = info_extra["urlInteiroTeor"]

                # Item só de votação da Redação Final (ex.: "Redação Final ao PL ...")
                redacao_final = bool(re.search(r"(?<!aguardando )reda[cç][aã]o\s+final", li.get_text(" ", strip=True), re.I))

                itens.append({
                    "id_principal": id_prop,
                    "codigo": codigo,
                    "redacao_final": redacao_final,
                    "ementa": ementa_final,
                    "autores": autores,
                    "relator": relator or "Não atribuído",
                    "situacao": situacao or "N/D",
                    "urlInteiroTeor": url_inteiro_teor,
                    "url": url,
                    "secao": secao_nome,
                    "tem_mais_autores": info_extra["tem_mais_autores"]
                })

            except Exception as e:
                logger.warning(f"⚠️ Erro ao processar item da pauta (seção {secao_nome}): {e}")

    logger.info(f"📊 Total de {len(itens)} proposições únicas coletadas.")
    return itens

# -----------------------------------------------------------------------------
# TESTE LOCAL DIRETO
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    # Aceita argumento de linha de comando ou usa evento padrão
    if len(sys.argv) > 1:
        try:
            evento_teste = int(sys.argv[1])
        except ValueError:
            logger.error("❌ ID do evento deve ser um número inteiro.")
            sys.exit(1)
    else:
        evento_teste = 79930  # Padrão para teste

    resultados = obter_itens_pauta(evento_teste)
    for i, r in enumerate(resultados, start=1):
        print(f"\n{i}. {r['codigo']} — {r['autores']}")
        print(f"   {r['ementa'][:120]}...")
        print(f"   Situação: {r['situacao']}")
        print(f"   Seção: {r['secao']}")
        print(f"   Inteiro teor: {r['urlInteiroTeor']}")
    print(f"\nTotal de proposições encontradas: {len(resultados)}")
