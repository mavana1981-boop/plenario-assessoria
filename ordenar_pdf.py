"""Ordenar os itens da pauta a partir do PDF da Ordem do Dia enviado pelo usuário.

Lê o PDF (o mesmo publicado pela Câmara: "SESSÃO DELIBERATIVA ... ORDEM DO DIA"),
extrai a sequência numerada de itens (Matéria sobre a Mesa + itens de Urgência,
Prioridade etc.) até a seção AVISOS, e casa cada item com os itens já carregados
no cache da pauta. Funções puras — sem Flask nem banco — para facilitar teste.
"""
import re
from io import BytesIO

# Tipo por extenso → sigla. Ordem importa: os mais longos primeiro.
_TIPOS = [
    (r'PROJETO\s+DE\s+LEI\s+DE\s+CONVERS[AÃ]O', 'PLV'),
    (r'PROJETO\s+DE\s+LEI\s+COMPLEMENTAR', 'PLP'),
    (r'PROJETO\s+DE\s+LEI', 'PL'),
    (r'PROPOSTA\s+DE\s+EMENDA\s+[AÀ]\s+CONSTITUI[CÇ][AÃ]O', 'PEC'),
    (r'MEDIDA\s+PROVIS[OÓ]RIA', 'MPV'),
    (r'PROJETO\s+DE\s+DECRETO\s+LEGISLATIVO', 'PDL'),
    (r'PROJETO\s+DE\s+RESOLU[CÇ][AÃ]O', 'PRC'),
    (r'PROPOSTA\s+DE\s+FISCALIZA[CÇ][AÃ]O\s+E\s+CONTROLE', 'PFC'),
    (r'MENSAGEM', 'MSC'),
    (r'REQUERIMENTO', 'REQ'),
]
_RE_TIPO = re.compile(
    r'(?P<tipo>' + '|'.join(t for t, _ in _TIPOS) + r')'
    r'\s+N[º°oa.]?\s*(?P<num>[\d.]+)(?:\s*[-–]\s*[A-Z])?\s*,?\s*D[EO]\s+(?P<ano>\d{4})',
    re.IGNORECASE,
)

# Início de item: "11" sozinho na linha, ou "6. Requerimento nº ..."
_RE_NUM_SOLTO = re.compile(r'^\s*(\d{1,3})\s*$')
_RE_NUM_PONTO = re.compile(r'^\s*(\d{1,3})\.\s+(\S.*)$')
_RE_REQ_SN = re.compile(r'\s*Requerimento\s+(?:s\s*/\s*n|sem\s+n[uú]mero)', re.IGNORECASE)
_RE_FIM = re.compile(r'^\s*AVISOS\s*$', re.IGNORECASE)


def _sigla_do_tipo(tipo_txt):
    for padrao, sigla in _TIPOS:
        if re.fullmatch(padrao, tipo_txt.strip(), re.IGNORECASE):
            return sigla
    return None


def _codigo_do_bloco(bloco):
    """Primeira proposição citada no início do bloco → ('PL', '6461', '2019')."""
    m = _RE_TIPO.search(re.sub(r'\s+', ' ', bloco[:400]))
    if not m:
        return None
    sigla = _sigla_do_tipo(re.sub(r'\s+', ' ', m.group('tipo')))
    num = m.group('num').replace('.', '').lstrip('0') or '0'
    return sigla, num, m.group('ano')


def texto_do_pdf(conteudo):
    import pdfplumber
    partes = []
    with pdfplumber.open(BytesIO(conteudo)) as pdf:
        for page in pdf.pages:
            partes.append(page.extract_text() or '')
    return '\n'.join(partes)


def extrair_itens_texto(texto):
    """Lista ordenada de itens da Ordem do Dia: [{'num', 'sigla', 'numero', 'ano',
    'codigo', 'rotulo'}]. Para na seção AVISOS."""
    linhas = (texto or '').replace('\xa0', ' ').splitlines()
    candidatos = []  # (num, [linhas do bloco])
    atual = None
    for i, ln in enumerate(linhas):
        if _RE_FIM.match(ln):
            break
        m1 = _RE_NUM_SOLTO.match(ln)
        m2 = _RE_NUM_PONTO.match(ln)
        if m1:
            # Só é item se a próxima linha começar com um tipo de proposição
            prox = linhas[i + 1] if i + 1 < len(linhas) else ''
            if _RE_TIPO.match(prox.strip()) or re.match(
                    r'^(' + '|'.join(t for t, _ in _TIPOS) + r')\b', prox.strip(), re.I):
                atual = (int(m1.group(1)), [])
                candidatos.append(atual)
                continue
        elif m2:
            atual = (int(m2.group(1)), [m2.group(2)])
            candidatos.append(atual)
            continue
        if atual is not None:
            atual[1].append(ln)

    itens, ultimo = [], 0
    for num, bloco_linhas in candidatos:
        if num <= ultimo:
            continue
        bloco = ' '.join(bloco_linhas)
        cod = _codigo_do_bloco(bloco)
        if not cod:
            continue
        sigla, numero, ano = cod
        rf = bool(re.match(r'\s*Reda[cç][aã]o\s+Final', bloco, re.I))
        rotulo = f"{sigla} {numero}/{ano}" + (' (Redação Final)' if rf else '')
        if _RE_REQ_SN.match(bloco):
            # REQ s/nº: casa pelo PL citado (o app guarda "REQ s/nº ao PL X/AAAA")
            rotulo = f"REQ s/nº ao {sigla} {numero}/{ano}"
        itens.append({'num': num, 'sigla': sigla, 'numero': numero, 'ano': ano,
                      'codigo': f"{sigla}{numero}/{ano}", 'rotulo': rotulo})
        ultimo = num
    return itens


_RE_COD_ITEM = re.compile(r'([A-Z]{2,5})\s*([\d.]+)(?:\s*-\s*[A-Z])?\s*/\s*(\d{4})')


def _codigos_do_item(item):
    """Códigos normalizados ('PL6461/2019') do item do cache — o primeiro é o principal."""
    cods = []
    for campo in ('projeto_original', 'projeto'):
        txt = (item.get(campo) or '').upper()
        txt = re.sub(r'\(.*?\)', '', txt)
        m = _RE_COD_ITEM.search(txt)
        if m:
            c = f"{m.group(1)}{m.group(2).replace('.', '').lstrip('0')}/{m.group(3)}"
            if c not in cods:
                cods.append(c)
    return cods


def casar_com_pauta(itens_pdf, itens_cache):
    """Casa os itens do PDF com os itens do cache (exceto extra pauta).
    Devolve dict com:
      ordem_ids        – id_principal na ordem do PDF; itens do app sem par no PDF vão ao fim
      casados          – [{'num','rotulo','id','projeto'}]
      faltando_no_app  – itens do PDF sem par no app
      fora_do_pdf      – itens do app sem par no PDF
    """
    pauta = [it for it in itens_cache if it.get('id_principal') and not it.get('eh_extra_pauta')]
    por_codigo, por_numano = {}, {}
    for it in pauta:
        for c in _codigos_do_item(it):
            por_codigo.setdefault(c, []).append(it)
            por_numano.setdefault(c.split('/')[0].lstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ') + '/' + c.split('/')[1], []).append(it)

    usados, casados, faltando = set(), [], []

    def livre(lst):
        return [it for it in lst if str(it['id_principal']) not in usados]

    for p in itens_pdf:
        cand = livre(por_codigo.get(p['codigo'], []))
        if not cand:
            # Sigla diferente entre PDF e API (ex.: MSC × MSG): casa por número/ano se for único
            cand = livre(por_numano.get(f"{p['numero']}/{p['ano']}", []))
            if len(cand) != 1:
                cand = []
        if cand:
            it = cand[0]
            usados.add(str(it['id_principal']))
            casados.append({'num': p['num'], 'rotulo': p['rotulo'],
                            'id': str(it['id_principal']),
                            'projeto': it.get('projeto') or it.get('projeto_original') or ''})
        else:
            faltando.append({'num': p['num'], 'rotulo': p['rotulo']})

    fora = []
    vistos = set()
    for it in pauta:
        idp = str(it['id_principal'])
        if idp not in usados and idp not in vistos:
            vistos.add(idp)
            fora.append({'id': idp, 'projeto': it.get('projeto') or it.get('projeto_original') or ''})

    return {
        'ordem_ids': [c['id'] for c in casados] + [f['id'] for f in fora],
        'casados': casados,
        'faltando_no_app': faltando,
        'fora_do_pdf': fora,
    }
