"""Leitor do Extrato Mensal (analítico) do Domínio Folha. (cópia de C:\\RoboALM\\conferencia_folha\\extrato.py)

ler_extrato(caminho) -> dict com empresa, empregados (rubricas, bases) e totais.
"""
import re
import pdfplumber

SPLIT_X = 305          # divisa entre coluna de proventos (esq.) e descontos (dir.)
NUM = r'\d[\d.]*,\d{2}'


def num(s):
    if s is None or s == '':
        return 0.0
    s = s.strip().replace('.', '').replace(',', '.')
    try:
        return float(s)
    except ValueError:
        return 0.0


def _linhas(page):
    """Agrupa palavras por linha. Retorna [(top, [words])]."""
    ws = page.extract_words(keep_blank_chars=False, use_text_flow=False, x_tolerance=1)
    ws.sort(key=lambda w: (round(w['top']), w['x0']))
    linhas = []
    for w in ws:
        if linhas and abs(linhas[-1][0] - w['top']) <= 2.5:
            linhas[-1][1].append(w)
        else:
            linhas.append([w['top'], [w]])
    for l in linhas:
        l[1].sort(key=lambda w: w['x0'])
    return linhas


def _txt(ws):
    return ' '.join(w['text'] for w in ws)


RUB = re.compile(r'^(?P<cod>\d{1,5})\s+(?P<desc>.*?)\s*(?P<nums>(?:' + NUM + r'\s*){0,2})\s*(?P<pd>\b[PD])(?:\s+(?P<inf>\*))?\s*$')
SOCOD = re.compile(r'^(?P<cod>\d{1,5})\s+(?P<desc>\D.*)$')
SONUM = re.compile(r'^(?P<nums>(?:' + NUM + r'\s*){1,2})\s*(?P<pd>[PD])(?:\s+(?P<inf>\*))?\s*$')


def _rubrica(m, cod=None, desc=None):
    nums = re.findall(NUM, m.group('nums'))
    valor = num(nums[-1]) if nums else 0.0
    ref = num(nums[0]) if len(nums) == 2 else None
    return {
        'cod': int(cod if cod is not None else m.group('cod')),
        'desc': (desc if desc is not None else m.group('desc')).strip(),
        'ref': ref,
        'valor': valor,
        'tipo': m.group('pd'),            # P provento / D desconto
        'informativa': bool(m.group('inf')),
    }


def _campo(rx, s, conv=None):
    m = re.search(rx, s)
    if not m:
        return None
    v = m.group(1).strip()
    return conv(v) if conv else v


def ler_extrato(caminho):
    pdf = pdfplumber.open(caminho)
    emp = {'arquivo': str(caminho), 'empregados': [], 'totais': {}, 'avisos': []}
    atual = None
    em_rubricas = False
    pend = {'L': None, 'R': None}
    secao = 'Folha Mensal'
    for page in pdf.pages:
        for top, ws in _linhas(page):
            full = _txt(ws)
            full = re.sub(r'(\d):(\d\d)\b', r'\1,\2', full)
            # cabeçalho da empresa
            if full.startswith('Empresa:') and 'codigo' not in emp:
                m = re.match(r'Empresa:\s+(\d+)\s+-\s+(.*?)\s+Página', full)
                if m:
                    emp['codigo'] = int(m.group(1)); emp['nome'] = m.group(2)
                continue
            m_doc = re.match(r'(CNPJ|CEI|CPF|CAEPF):\s+([\d./-]+)', full)
            if m_doc and 'cnpj' not in emp:
                emp['tipo_id'], emp['cnpj'] = m_doc.group(1), m_doc.group(2); continue
            if full.startswith('Competência:') and 'competencia' not in emp:
                emp['competencia'] = _campo(r'Competência:\s+(\d\d/\d{4})', full); continue
            if full.startswith('Cálculo:') and 'calculo' not in emp:
                emp['calculo'] = _campo(r'Cálculo:\s+(.*?)\s+Horas', full); continue
            if full in ('Folha Mensal', 'Folha Complementar', 'Complementar', 'Férias', 'Rescisão',
                        'Adiantamento', '13º Salário', 'Folha Mensal e Complementar'):
                secao = full; continue
            # início de empregado / contribuinte / estagiário
            m = re.match(r'(Empr\.|Contr|Estag\.?|Estagiário):\s+(\d+)\s+(.*?)\s*Situação:\s+(.*?)\s*CPF:\s+([\d.\-]+)\s+Adm:\s+(\d\d/\d\d/\d{4})', full)
            if m:
                atual = {
                    'tipo': {'Empr.': 'empregado', 'Contr': 'contribuinte'}.get(m.group(1), 'estagiario'),
                    'cod': int(m.group(2)), 'nome': m.group(3).strip(), 'situacao': m.group(4).strip(),
                    'cpf': m.group(5), 'admissao': m.group(6), 'secao': secao, 'rubricas': [],
                }
                emp['empregados'].append(atual)
                em_rubricas = False
                pend = {'L': None, 'R': None}
                continue
            if atual is not None and full.startswith('Vínculo:'):
                atual['vinculo'] = _campo(r'Vínculo:\s+(.*?)\s+CC:', full)
                atual['horas_mes'] = _campo(r'Horas Mês:\s+(' + NUM + ')', full, num)
                continue
            if atual is not None and full.startswith('Cargo:'):
                m2 = re.match(r'Cargo:\s+(\d+)\s+(.*?)\s+C\.B\.O:\s+(\d*)', full)
                if m2:
                    atual['cargo_cod'] = int(m2.group(1)); atual['cargo'] = m2.group(2).strip(); atual['cbo'] = m2.group(3)
                atual['salario'] = _campo(r'Salário:\s+(' + NUM + ')', full, num)
                em_rubricas = True
                continue
            if atual is not None and full.startswith('ND:'):
                em_rubricas = False
                atual['proventos'] = _campo(r'Proventos:\s+(' + NUM + ')', full, num)
                atual['descontos'] = _campo(r'Descontos:\s+(' + NUM + ')', full, num)
                atual['liquido'] = _campo(r'Líquido:\s+(-?' + NUM + ')', full, num)
                continue
            if atual is not None and full.startswith('NF:'):
                atual['base_inss'] = _campo(r'Base INSS:\s+(' + NUM + ')', full, num)
                atual['base_fgts'] = _campo(r'Base FGTS:\s+(' + NUM + ')', full, num)
                atual['valor_fgts'] = _campo(r'Valor FGTS:\s+(' + NUM + ')', full, num)
                atual['base_irrf'] = _campo(r'Base IRRF:\s+(' + NUM + ')', full, num)
                atual = atual  # continua até próximo empregado
                continue
            if full.startswith(('Totais por', 'Resumo por Rubrica', 'Total Geral')):
                em_rubricas = False
                atual = None if full.startswith('Resumo') else atual
                continue
            # totais da empresa (pág. final)
            for rot, chave in (('Base do FGTS:', 'base_fgts'), ('Valor do FGTS:', 'valor_fgts'),
                               ('Base FGTS Rescisório:', 'base_fgts_resc'), ('Valor FGTS Rescisório:', 'valor_fgts_resc'),
                               ('Valor do FGTS Aprendiz:', 'valor_fgts_aprendiz'), ('Total INSS:', 'total_inss'),
                               ('Segurados:', 'inss_segurados'), ('Valor Total do IRRF:', 'total_irrf'),
                               ('Valor FGTS Resc. mês ant.:', 'valor_fgts_resc_ant')):
                if rot in full and chave not in emp['totais']:
                    v = re.search(re.escape(rot) + r'\s+(-?' + NUM + r'|0)', full)
                    if v:
                        emp['totais'][chave] = num(v.group(1))
            if not em_rubricas or atual is None:
                continue
            # linha de rubricas: separa colunas
            for lado, parte in (('L', [w for w in ws if w['x0'] < SPLIT_X]), ('R', [w for w in ws if w['x0'] >= SPLIT_X])):
                if not parte:
                    continue
                t = re.sub(r'(\d):(\d\d)\b', r'\1,\2', _txt(parte)).strip()
                m = RUB.match(t)
                if m and re.search(NUM, m.group('nums') or '') or (m and m.group('inf')):
                    if not re.search(r'\S', m.group('desc')):
                        m = None
                if m:
                    r = _rubrica(m); r['lado'] = lado
                    atual['rubricas'].append(r); pend[lado] = None
                    continue
                m = SONUM.match(t)
                if m and pend[lado]:
                    r = _rubrica(m, *pend[lado]); r['lado'] = lado
                    atual['rubricas'].append(r); pend[lado] = None
                    continue
                m = SOCOD.match(t)
                if m:
                    pend[lado] = (m.group('cod'), m.group('desc'))
                    continue
                emp['avisos'].append(f"linha não lida ({atual['nome']}): {t}")
    pdf.close()
    return emp


if __name__ == '__main__':
    import sys, json
    print(json.dumps(ler_extrato(sys.argv[1]), ensure_ascii=False, indent=1)[:6000])
