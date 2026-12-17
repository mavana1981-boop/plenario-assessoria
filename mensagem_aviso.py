"""Gera, a partir de um aviso do Infoleg, a mensagem no mesmo modelo do botão "Mensagens Plenário".

Os modelos são os mesmos de static/mensagens.js (apresentação, votação nominal, resultado, resultado de
requerimento, iniciada/encerrada). Quando a proposição não é identificada no aviso, a mensagem sai no
modelo com o espaço da proposição em branco.

`gerar_mensagem(titulo, texto, buscar_item)` é pura: `buscar_item(sigla, numero, ano, ordem)` é quem
consulta a pauta (devolve um dict com projeto/ementa/autor/relator/orientacao/resumo ou None).
"""
import re
import unicodedata

SIGLAS = r'PLP|PLN|PLV|PEC|MPV|MP|PDL|PDC|PRC|PL|REQ|RCP|INC|RIC'
_RE_PROP = re.compile(
    r'\b(' + SIGLAS + r')\.?\s*(?:n[º°o.]*\s*)?(\d[\d.]*)\s*/\s*(\d{2,4})\b', re.I)
_RE_ITEM = re.compile(r'\bitem\s*(?:n[º°o.]*\s*)?(\d{1,3})\b', re.I)


def _norm(t):
    t = unicodedata.normalize('NFKD', (t or '').lower())
    return ''.join(ch for ch in t if not unicodedata.combining(ch))


def _strip_html(t):
    t = re.sub(r'<(strong|b)>(.*?)</\1>', r'*\2*', t or '', flags=re.I | re.S)
    t = re.sub(r'<(em|i)>(.*?)</\1>', r'_\2_', t, flags=re.I | re.S)
    t = re.sub(r'<[^>]+>', '', t)
    t = t.replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>').replace('&nbsp;', ' ')
    return re.sub(r'\*\*(.*?)\*\*', r'*\1*', t).strip()


LACUNA = '_____'  # espaço à vista para completar antes de enviar


def linha_autor(extras):
    """Linha do autor do requerimento ("_Autor: Dep. Pedro Uczai (PT/SC)_"), quando se sabe."""
    a = (extras or {}).get('autor')
    return f'\n_Autor: {a}_' if a else ''


def _neg(t):
    """*negrito*; sem texto, vira lacuna (*_____*)."""
    return f'*{t or LACUNA}*'


# ─── Leitura do aviso ────────────────────────────────────────────────────────
# Nome por extenso → sigla ("Projeto de Lei nº 6.155, de 2026" → PL 6155/2026)
_EXTENSO = [
    (r'projeto\s+de\s+lei\s+complementar', 'PLP'),
    (r'projeto\s+de\s+lei\s+de\s+convers[aã]o', 'PLV'),
    (r'projeto\s+de\s+lei\s+do\s+congresso(?:\s+nacional)?', 'PLN'),
    (r'projeto\s+de\s+lei', 'PL'),
    (r'proposta\s+de\s+emenda\s+(?:[àa]\s+)?constitui[cç][aã]o', 'PEC'),
    (r'medida\s+provis[oó]ria', 'MPV'),
    (r'projeto\s+de\s+decreto\s+legislativo', 'PDL'),
    (r'projeto\s+de\s+resolu[cç][aã]o', 'PRC'),
    (r'requerimento', 'REQ'),
]
_RE_EXTENSO = re.compile(
    r'\b(' + '|'.join(p for p, _ in _EXTENSO) + r')\s*(?:n[º°o.]*\s*)?(\d[\d.]*)\s*(?:,\s*de\s*|/\s*)(\d{4})\b', re.I)


def _sigla_extenso(nome):
    n = re.sub(r'\s+', ' ', nome.lower())
    for padrao, sigla in _EXTENSO:
        if re.fullmatch(padrao, n, re.I):
            return sigla
    return None


def extrair_proposicoes(texto):
    """Lista de (sigla, numero, ano) na ordem em que aparecem (aceita sigla ou nome por extenso)."""
    achados = []
    for m in _RE_PROP.finditer(texto or ''):
        achados.append((m.start(), m.group(1), m.group(2), m.group(3)))
    for m in _RE_EXTENSO.finditer(texto or ''):
        sig = _sigla_extenso(m.group(1))
        if sig:
            achados.append((m.start(), sig, m.group(2), m.group(3)))
    out = []
    for _, sigla, num, ano in sorted(achados):
        sigla = sigla.upper()
        if sigla == 'MP':
            sigla = 'MPV'
        num = num.replace('.', '').lstrip('0') or '0'
        if len(ano) == 2:
            ano = '20' + ano
        if (sigla, num, ano) not in out:
            out.append((sigla, num, ano))
    return out


def _extrair_proposicoes_antigo(texto):
    out = []
    for m in _RE_PROP.finditer(texto or ''):
        sigla = m.group(1).upper()
        if sigla == 'MP':
            sigla = 'MPV'
        num = m.group(2).replace('.', '').lstrip('0') or '0'
        ano = m.group(3)
        if len(ano) == 2:
            ano = '20' + ano
        if (sigla, num, ano) not in out:
            out.append((sigla, num, ano))
    return out


def _placar(t):
    sim = re.search(r'\bsim\s*[:=\-]?\s*(\d{1,3})\b', t) or re.search(r'\b(\d{1,3})\s*(?:votos?\s*)?sim\b', t)
    nao = re.search(r'\bnao\s*[:=\-]?\s*(\d{1,3})\b', t) or re.search(r'\b(\d{1,3})\s*(?:votos?\s*)?nao\b', t)
    if not (sim and nao):
        return None
    ab = (re.search(r'\babst(?:encao|encoes|\.)?\s*[:=\-]?\s*(\d{1,3})\b', t)
          or re.search(r'\b(\d{1,3})\s*abst', t))
    return {'sim': sim.group(1), 'nao': nao.group(1), 'abs': ab.group(1) if ab else ''}


def _tipo_requerimento(t):
    if 'urgencia' in t:
        return 'Urgência'
    if re.search(r'retirada? de pauta', t):
        return 'Retirada de Pauta'
    if re.search(r'adiamento d[ae] (discussao)', t):
        return 'Adiamento de Discussão'
    if re.search(r'adiamento d[ae] (votacao)', t):
        return 'Adiamento de Votação'
    if 'adiamento' in t:
        return 'Adiamento'
    if 'encerramento' in t:
        return 'Encerramento de Discussão'
    return ''


def _eh_requerimento(t):
    """O Infoleg nem sempre escreve "requerimento": "Votação nominal ... - URGÊNCIA PARA
    APRECIAÇÃO DO PL 2338/2023" também é votação de requerimento (de urgência)."""
    return bool('requerimento' in t or re.search(r'\breq\b', t)
                or re.search(r'\burgencia (para|de) (a )?(apreciacao|votacao|o |a |\w{2,4} \d)', t)
                or re.search(r'\bretirada? de pauta|\badiamento d[aeo]s? (discussao|votacao)', t)
                or re.search(r'\bencerramento da discussao', t))


def _objeto_votacao(t, texto_original):
    """Objeto da votação nominal, no mesmo vocabulário do modal. '' quando não dá para saber."""
    if _eh_requerimento(t):
        tr = _tipo_requerimento(t)
        return f'Requerimento de {tr}' if tr else 'Requerimento'
    m = re.search(r'\b(?:dtq|dvs|destaque)\s*(?:n[º°o.]*\s*)?(\d+)(?:\s*\(([^)]{2,40})\))?', texto_original, re.I)
    if m:
        partido = _partido(m.group(2)) if m.group(2) and not re.search(r'\d', m.group(2)) else ''
        return f'DTQ {m.group(1)}' + (f' ({partido})' if partido else '')
    if re.search(r'\bdtq\b|\bdestaque', t):
        return 'DTQ'
    if 'subemenda substitutiva' in t:
        return 'Subemenda Substitutiva'
    if 'emenda substitutiva' in t:
        return 'Emenda Substitutiva'
    if 'substitutivo' in t:
        return 'Substitutivo'
    if 'redacao final' in t:
        return 'Redação Final'
    if re.search(r'\bmerito\b|texto[- ]base|\bparecer\b', t):
        return 'Mérito'
    return ''


def _partido(t):
    """"Fdr PSOL-REDE" → "Federação PSOL-REDE"; "" quando vazio."""
    t = ' '.join(str(t or '').split())
    return re.sub(r'^Fdr\.?\s*', 'Federação ', t, flags=re.I)


def completar_destaque(objeto, destaques):
    """("DTQ 4 (PL)", descrição) a partir de "DTQ 4" e da lista de destaques da proposição
    ([{numero: "DTQ 4", autoria: "PL", descricao: ...}]). Sem correspondência, devolve o objeto como veio."""
    m = re.match(r'DTQ (\d+)(?: \((.*)\))?$', objeto or '')
    if not m:
        return objeto, ''
    for d in destaques or []:
        n = re.search(r'(\d+)', str(d.get('numero') or ''))
        if n and n.group(1).lstrip('0') == m.group(1).lstrip('0'):
            partido = m.group(2) or _partido(d.get('autoria'))
            return f'DTQ {m.group(1)}' + (f' ({partido})' if partido else ''), (d.get('descricao') or '').strip()
    return objeto, ''


def classificar(titulo, texto):
    """Devolve (tipo, extras) — tipo no vocabulário do mensagens.js — ou (None, {})."""
    bruto = f'{titulo or ""}\n{texto or ""}'
    t = _norm(bruto)
    if not t.strip():
        return None, {}

    if 'ordem do dia' in t and re.search(r'\binicia|\babert', t):
        return 'iniciada', {}
    if 'ordem do dia' in t and re.search(r'encerrad|\bencerra', t):
        return 'encerrada_ordem', {}
    if re.search(r'(encerrad[ao]|encerramento d[ae]|encerra(?:-se)? a)\s.{0,20}\bsessao|sessao\s.{0,25}encerrad', t):
        return 'encerrada_sessao', {}

    aprov = bool(re.search(r'\baprovad[ao]s?\b|\baprovou\b', t))
    rejeit = bool(re.search(r'\brejeitad[ao]s?\b|\brejeitou\b', t))
    placar = _placar(t)

    if aprov or rejeit:
        # Resultado de emenda/destaque isolado não é o resultado do item — não há modelo para isso.
        if re.search(r'(aprovad|rejeitad)[ao]s?\s+(a|as|o|os)\s+(emenda|emendas|destaque|destaques|dtq|subemenda)\b'
                     r'(?!\s+substitutiva)', t):
            return None, {}
        if _eh_requerimento(t):
            if placar:
                res = 'aprovado_nominal' if aprov and not rejeit else 'rejeitado_nominal'
            elif aprov and not rejeit:
                res = 'aprovado_simbolico'
            else:
                res = 'rejeitado_nominal'
            return 'resultado_req', {'req': _tipo_requerimento(t), 'resultado': res,
                                     'votos': placar or {'sim': '', 'nao': '', 'abs': ''}}
        if placar:
            return ('aprovado_nominal' if aprov and not rejeit else 'rejeitado_nominal'), {'votos': placar}
        if aprov and not rejeit:
            return 'aprovado_simbolico', {}
        return 'rejeitado_nominal', {'votos': {'sim': '', 'nao': '', 'abs': ''}}

    # "Abertura do painel" é a abertura do registro de presença da sessão, não votação.
    if re.search(r'abertura do painel|abert[ao] o painel|painel (eletronico )?aberto', t) and 'votacao' not in t:
        return None, {}

    # Fim da votação nominal: o resultado vem num aviso próprio (resultado_votacao.py), com o placar da API.
    if re.search(r'votacao nominal encerrad|encerrad[ao] a votacao nominal|encerramento da votacao nominal', t):
        return None, {}

    if re.search(r'votacao nominal|processo nominal|em votacao nominal|votacao no painel|painel de votacao', t):
        extras = {'objeto': _objeto_votacao(t, bruto)}
        # Infoleg: "... - DTQ 14 - BLOCO UNIÃO - PARTE FINAL DO § 10 ..." → partido e objeto vêm no próprio aviso
        m = re.search(r'\b(?:dtq|dvs|destaque)\s*(?:n[º°o.]*\s*)?(\d+)\s+[-–—]\s+(.{2,40}?)\s+[-–—]\s+([^\n]+)', bruto, re.I)
        if m and not re.search(r'\d', m.group(2)):
            extras['objeto'] = f'DTQ {m.group(1)} ({_partido(m.group(2))})'
            extras['descricao_dtq'] = m.group(3).strip()
        return 'votacao', extras

    if re.search(r'\bem (discussao|apreciacao|votacao)\b|\banunciad[ao]\b|\bpassa-se (a|ao)\b|\bchamad[ao] o item\b'
                 r'|\bem pauta\b|\bitem \d', t):
        return 'apresentacao', {}

    return None, {}


# ─── Montagem (mesmos modelos do static/mensagens.js) ────────────────────────
def montar(tipo, item, extras):
    item = item or {}
    projeto = (item.get('projeto') or '').strip()
    proj_l = projeto or LACUNA
    resumo = (item.get('resumo') or '').strip()
    ori = (item.get('orientacao') or '').strip()
    ori = _strip_html(ori).upper() if ori else 'A DEFINIR'

    if tipo == 'apresentacao':
        ementa = _strip_html(item.get('ementa') or '')
        linhas = ['🔵 Em apreciação:']
        if resumo:
            linhas.append(f'* *{proj_l} — {resumo}*')
        else:
            linhas.append(f'* {_neg(projeto)}')
        linhas.append(f'*Ementa:* _{ementa}_' if ementa else f'*Ementa:* {LACUNA}')
        autor = (item.get('autor') or '').strip()
        relator = (item.get('relator') or '').strip()
        ar = [f'*Autor:* {autor}' if autor and autor != 'N/D' else f'*Autor:* {LACUNA}']
        if relator and relator != 'Não atribuído':
            ar.append(f'*Relator:* {relator}')
        linhas.append('\n'.join(ar))
        return '\n\n'.join(linhas)

    if tipo == 'aprovado_simbolico':
        linha = f'*{projeto}* — *{resumo}*' if (projeto and resumo) else _neg(projeto)
        return f'✅ O {linha} foi *APROVADO SIMBOLICAMENTE*'

    if tipo == 'votacao':
        obj = extras.get('objeto') or ''
        linha_resumo = _neg(resumo or projeto)
        desc = (extras.get('descricao_dtq') or '').strip()
        linha_desc = f'\n{desc}' if desc else ''
        return (f'‼ *ATENÇÃO* ‼\n\n*VOTAÇÃO NOMINAL EM PLENÁRIO AGORA*\n\n'
                f'{"_" + obj + "_" if obj else LACUNA} - {proj_l}{linha_desc}\n\n{linha_resumo}\n\n*OPOSIÇÃO ORIENTA: {ori}*')

    if tipo == 'iniciada':
        return '🟢 *INICIADA A ORDEM DO DIA*\n\nA Ordem do Dia foi iniciada no Plenário da Câmara dos Deputados.'
    if tipo == 'encerrada_ordem':
        return '🔴 *ENCERRADA A ORDEM DO DIA*\n\nA Ordem do Dia foi encerrada no Plenário da Câmara dos Deputados.'
    if tipo == 'encerrada_sessao':
        return ('⛔ *ENCERRADA A SESSÃO DELIBERATIVA*\n\n'
                'A Sessão Deliberativa foi encerrada no Plenário da Câmara dos Deputados.')

    if tipo == 'resultado_req':
        req = extras.get('req') or ''
        res = extras.get('resultado')
        v = extras.get('votos') or {'sim': '', 'nao': '', 'abs': ''}
        proj = f'do {_neg(projeto)}'
        base = f'O Requerimento de {_neg(req)} {proj}'
        autor = linha_autor(extras)
        if res == 'aprovado_simbolico':
            return f'✅ {base} foi *APROVADO SIMBOLICAMENTE*{autor}'
        linha_abs = f'\n*Abstenção*: {v["abs"]} votos' if v.get('abs') else ''
        votos = f'\n*SIM*: {v.get("sim") or LACUNA} votos\n*NÃO*: {v.get("nao") or LACUNA} votos{linha_abs}'
        if res == 'aprovado_nominal':
            return f'✅ {base} foi *APROVADO*{autor}{votos}'
        return f'❌ {base} foi *REJEITADO*{autor}{votos}'

    if tipo in ('aprovado_nominal', 'rejeitado_nominal'):
        v = extras.get('votos') or {'sim': '', 'nao': '', 'abs': ''}
        aprovado = tipo == 'aprovado_nominal'
        linha_abs = f'\n*Abstenção*: {v["abs"]} votos' if v.get('abs') else ''
        return (f'{"✅" if aprovado else "❌"} O {_neg(projeto)} foi *{"APROVADO" if aprovado else "REJEITADO"}*'
                f'\n*SIM*: {v.get("sim") or LACUNA} votos\n*NÃO*: {v.get("nao") or LACUNA} votos{linha_abs}')
    return ''


VERSAO = '4'  # mude quando o reconhecimento mudar: os avisos do log são refeitos uma vez

ROTULOS = {
    'apresentacao': 'Apresentação', 'votacao': 'Votação nominal', 'aprovado_simbolico': 'Aprovado simbolicamente',
    'aprovado_nominal': 'Aprovado (nominal)', 'rejeitado_nominal': 'Rejeitado',
    'rejeitado_simbolico': 'Rejeitado simbolicamente', 'resultado_req': 'Resultado de requerimento',
    'iniciada': 'Iniciada a Ordem do Dia', 'encerrada_ordem': 'Encerrada a Ordem do Dia',
    'encerrada_sessao': 'Encerrada a sessão',
}


def _lista_props(prop_padrao):
    """Aceita uma proposição (sigla, num, ano) ou uma lista delas, sem repetir."""
    if not prop_padrao:
        return []
    lista = [prop_padrao] if isinstance(prop_padrao[0], str) else list(prop_padrao)
    out = []
    for p in lista:
        p = tuple(p)
        if len(p) == 3 and p not in out:
            out.append(p)
    return out


_PALAVRAS_VAZIAS = {'bloco', 'fdr', 'federacao', 'partido', 'lider', 'lideranca', 'do', 'da', 'de', 'dos', 'das',
                    'o', 'a', 'e', 'ao', 'para', 'texto', 'dtq', 'destaque'}


def _palavras(t):
    return {w for w in re.findall(r'[a-z0-9]+', _norm(t)) if w not in _PALAVRAS_VAZIAS and len(w) > 1}


def destaque_confere(extras, destaques):
    """True se a lista de destaques da matéria tem o DTQ do aviso (mesmo número e, quando o aviso traz,
    o mesmo partido ou o mesmo objeto)."""
    m = re.match(r'DTQ (\d+)(?: \((.*)\))?$', (extras or {}).get('objeto') or '')
    if not m:
        return False
    partido = _palavras(m.group(2) or '')
    desc = _palavras((extras or {}).get('descricao_dtq') or '')
    for d in destaques or []:
        n = re.search(r'(\d+)', str(d.get('numero') or ''))
        if not n or n.group(1).lstrip('0') != m.group(1).lstrip('0'):
            continue
        if not partido and not desc:
            return True
        if partido and partido & _palavras(d.get('autoria')):
            return True
        if desc and len(desc & _palavras(d.get('descricao'))) >= min(2, len(desc)):
            return True
    return False


def _materia_do_destaque(extras, candidatos, buscar_item, buscar_destaques):
    """Primeira matéria candidata (da mais recente para a mais antiga) em que o destaque do aviso existe."""
    for sigla, num, ano in candidatos[:8]:
        try:
            item = buscar_item(sigla, num, ano, None)
            if item and item.get('id_principal') and destaque_confere(extras, buscar_destaques(item['id_principal'])):
                return item
        except Exception:
            continue
    return None


def gerar_mensagem(titulo, texto, buscar_item=None, buscar_destaques=None, prop_padrao=None):
    """Devolve (tipo, mensagem). (None, '') quando o aviso não corresponde a nenhum modelo.
    `buscar_destaques(id_proposicao)` → destaques da matéria, para completar "DTQ 4" com partido e objeto.
    `prop_padrao` (sigla, num, ano) → matéria em votação, para votação nominal de destaque sem proposição no aviso."""
    tipo, extras = classificar(titulo, texto)
    if not tipo:
        return None, ''
    item = None
    if tipo not in ('iniciada', 'encerrada_ordem', 'encerrada_sessao'):
        bruto = f'{titulo or ""}\n{texto or ""}'
        props = extrair_proposicoes(bruto)
        # Em requerimento, a proposição da mensagem é a matéria a que ele se refere, não o REQ.
        if tipo == 'resultado_req' or (tipo == 'votacao' and (extras.get('objeto') or '').startswith('Requerimento')):
            props = [p for p in props if p[0] != 'REQ'] or props
        dtq_sem_prop = (not props and tipo == 'votacao' and (extras.get('objeto') or '').startswith('DTQ'))
        if dtq_sem_prop and prop_padrao:
            candidatos = _lista_props(prop_padrao)
            if buscar_item and buscar_destaques and re.match(r'DTQ \d+', extras.get('objeto') or ''):
                # Só usa a matéria se o destaque existir nela (número + partido/objeto). Sem confirmação,
                # a proposição fica em branco: matéria errada na mensagem é pior que lacuna.
                item = _materia_do_destaque(extras, candidatos, buscar_item, buscar_destaques)
                props = []
            else:
                props = candidatos[:1]
        m_item = _RE_ITEM.search(bruto)
        ordem = m_item.group(1) if m_item else None
        if buscar_item and not item:
            for sigla, num, ano in props:
                item = buscar_item(sigla, num, ano, None)
                if item:
                    break
            if not item and ordem and not props:
                item = buscar_item(None, None, None, ordem)
        if not item and props:
            sigla, num, ano = props[0]
            item = {'projeto': f'{sigla} {num}/{ano}'}
    if (tipo == 'votacao' and buscar_destaques and (item or {}).get('id_principal')
            and re.match(r'DTQ \d+', extras.get('objeto') or '')):
        try:
            obj, desc = completar_destaque(extras['objeto'], buscar_destaques(item['id_principal']))
            extras['objeto'] = obj
            if desc:
                extras['descricao_dtq'] = desc
        except Exception:
            pass
    return tipo, montar(tipo, item, extras)
