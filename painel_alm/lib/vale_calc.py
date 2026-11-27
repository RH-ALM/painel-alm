"""Vale Alimentação / Reembolso — conciliação automática e geração de recibos.

Entrada: PDFs da relação do Domínio e dos recibos de pagamento (folha).
Regras (cláusulas da CCT de Transportes de Joinville):
  - Reembolso (viagem fora do domicílio): R$ 93,00 por dia.
  - Vale alimentação (escritório, cláusula sétima): R$ 25,30 por dia.
  - Dias = dias úteis (seg a sex) do mês, sem feriados e sem afastamentos.
  - Mês cheio sem afastamento: dias do acordo (padrão 26).
"""
import re
import io
import zipfile
import unicodedata
import datetime as dt
from collections import defaultdict

UNIT_REEMB = 93.00
UNIT_VALE = 25.30
DIAS_MES_CHEIO = 26


def norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).upper().strip()


def _tokens(s):
    stop = {"LTDA", "ME", "EPP", "DE", "DA", "DO", "E", "TRANSPORTES", "TRANSPORTE"}
    return {t for t in re.split(r"[^A-Z0-9]+", norm(s)) if len(t) > 2 and t not in stop}


def brl_to_float(s):
    return float(s.replace(".", "").replace(",", "."))


def extrair_texto(pdf_bytes):
    import pdfplumber
    paginas = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for p in pdf.pages:
            paginas.append(p.extract_text() or "")
    return "\n".join(paginas)


# ---------------------------------------------------------------- relação
RE_EMP = re.compile(r"^Empresa:\s*(.+?)\s+P[áa]gina")
RE_ID = re.compile(r"^(CNPJ|CEI|CAEPF|CPF):\s*(\S+)")
RE_LINHA_REL = re.compile(r"^(\d+)\s+(.+?)\s+(\d{1,3}(?:\.\d{3})*,\d{2})\b")


def parse_relacao(texto):
    """Retorna lista de empresas: {empresa, tipo_id, id, linhas:[{codigo,nome,valor}]}."""
    empresas, cur = [], None
    for linha in texto.splitlines():
        linha = linha.strip()
        m = RE_EMP.match(linha)
        if m:
            cur = {"empresa": m.group(1).strip(), "tipo_id": None, "id": None, "linhas": []}
            empresas.append(cur)
            continue
        if cur is None:
            continue
        m = RE_ID.match(linha)
        if m and cur["id"] is None:
            cur["tipo_id"], cur["id"] = m.group(1), m.group(2)
            continue
        m = RE_LINHA_REL.match(linha)
        if m and not linha.startswith("Total"):
            cur["linhas"].append({"codigo": m.group(1), "nome": m.group(2).strip(),
                                  "valor": brl_to_float(m.group(3))})
    return empresas


# ---------------------------------------------------------------- recibos
RE_ID_REC = re.compile(r"^(CNPJ|CEI|CAEPF|CPF):\s*(\S+)")
RE_FUNC = re.compile(r"^(\d+)\s+(.+?)\s+(\d{4,6})\s+\d+\s+\d+\s*$")
RE_ADM = re.compile(r"Admiss\S*:\s*(\d{2}/\d{2}/\d{4})")


def parse_recibo(texto, nome_arquivo=""):
    """Um PDF de recibos (folha de um mês) → {empresa, id, funcionarios:{(codigo,nome):{...}}}."""
    linhas = [l.strip() for l in texto.splitlines()]
    empresa, tipo_id, id_ = None, None, None
    for i, l in enumerate(linhas):
        m = RE_ID_REC.match(l)
        if m:
            tipo_id, id_ = m.group(1), m.group(2)
            j = i - 1
            while j >= 0 and not linhas[j]:
                j -= 1
            empresa = linhas[j] if j >= 0 else None
            break
    funcs = {}
    for i, l in enumerate(linhas):
        m = RE_FUNC.match(l)
        if not m:
            continue
        codigo, nome = m.group(1), m.group(2).strip()
        bloco = linhas[i:i + 25]
        adm = None
        for b in bloco[:4]:
            ma = RE_ADM.search(b)
            if ma:
                adm = ma.group(1)
                break
        pro_labore = any("PRO-LABORE" in b.upper() for b in bloco)
        key = (codigo, norm(nome))
        if key not in funcs:
            funcs[key] = {"codigo": codigo, "nome": nome, "adm": adm,
                          "pro_labore": pro_labore, "ferias": any("HORAS FERIAS" in b for b in bloco)}
        elif adm and not funcs[key]["adm"]:
            funcs[key]["adm"] = adm
    return {"arquivo": nome_arquivo, "empresa": empresa, "tipo_id": tipo_id, "id": id_,
            "funcionarios": funcs}


def casar_empresa(emp_rel, recibos):
    """Escolhe o recibo da empresa: pelo CNPJ/CEI quando bate, senão pelo nome."""
    dig_rel = re.sub(r"\D", "", emp_rel["id"] or "")
    melhor, melhor_score = None, 0.0
    for r in recibos:
        if re.sub(r"\D", "", r["id"] or "") == dig_rel and dig_rel:
            return r
        t_rel, t_rec = _tokens(emp_rel["empresa"]), _tokens(r["empresa"] or "")
        if not t_rel or not t_rec:
            continue
        score = len(t_rel & t_rec) / len(t_rel)
        if score > melhor_score:
            melhor, melhor_score = r, score
    return melhor if melhor_score >= 0.5 else None


def achar_funcionario(nome, funcs):
    partes = [p for p in norm(nome).split() if len(p) > 2]
    if not partes:
        return None
    for f in funcs.values():
        p2 = [p for p in norm(f["nome"]).split() if len(p) > 2]
        if p2 and p2[0] == partes[0] and p2[-1] == partes[-1]:
            return f
    return None


# ---------------------------------------------------------------- dias
def _competencia(comp):
    """'10/2026' -> (primeiro dia, ultimo dia)."""
    mes, ano = (int(x) for x in comp.split("/"))
    ini = dt.date(ano, mes, 1)
    prox = dt.date(ano + (mes == 12), (mes % 12) + 1, 1)
    return ini, prox - dt.timedelta(days=1)


def _excluido(d, afastamentos):
    for af in afastamentos:
        if af["tipo"] == "Rescisão":
            if d > af["inicio"]:
                return True
        elif af["inicio"] <= d <= af["fim"]:
            return True
    return False


def feriados_do_mes(competencia):
    """Feriados nacionais + Joinville (09/03) que caem na competência mm/aaaa."""
    ini, fim = _competencia(competencia)
    y = ini.year
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    pascoa = dt.date(y, (h + l - 7 * m + 114) // 31, ((h + l - 7 * m + 114) % 31) + 1)
    fixos = [(1, 1), (3, 9), (4, 21), (5, 1), (9, 7), (10, 12), (11, 2), (11, 15), (11, 20), (12, 25)]
    todos = {dt.date(y, mm, dd) for mm, dd in fixos}
    todos |= {pascoa - dt.timedelta(days=47), pascoa - dt.timedelta(days=2), pascoa + dt.timedelta(days=60)}
    return sorted(d for d in todos if ini <= d <= fim)


def calcular_dias(adm, afastamentos, ini, fim, feriados):
    """Dias uteis (seg a sex, sem feriado, sem afastamento) e se o mes e cheio.
    Retorna (dias_uteis, mes_cheio)."""
    inicio, admitido_no_mes = ini, False
    if adm:
        a = dt.datetime.strptime(adm, "%d/%m/%Y").date()
        if a > ini:
            inicio, admitido_no_mes = a, True
    uteis, afastado = 0, False
    d = inicio
    while d <= fim:
        if d.weekday() < 5 and d not in feriados:
            if _excluido(d, afastamentos):
                afastado = True
            else:
                uteis += 1
        d += dt.timedelta(days=1)
    return uteis, (not admitido_no_mes and not afastado)


def verba_da_linha(valor):
    """Vale R$25,30 quando o valor e multiplo de 25,30 e nao de 93."""
    cents = round(valor * 100)
    if cents % 9300 != 0 and cents % 2530 == 0:
        return "Vale", UNIT_VALE
    return "Reembolso", UNIT_REEMB


def achar_nome(a, b):
    pa = [p for p in norm(a).split() if len(p) > 2]
    pb = [p for p in norm(b).split() if len(p) > 2]
    return bool(pa and pb and pa[0] == pb[0] and pa[-1] == pb[-1])


# ---------------------------------------------------------------- conciliacao
def conciliar(relacao, recibos, afastamentos, competencia, feriados):
    """Compara cada linha da relacao com o recibo. Retorna lista de dicts."""
    ini, fim = _competencia(competencia)
    resultado = []
    usados = {}      # recibos que casaram com alguma empresa da relação
    casados = set()  # funcionários do recibo que casaram com alguma linha da relação
    for emp in relacao:
        rec = casar_empresa(emp, recibos)
        if rec:
            usados[rec["arquivo"]] = rec
        for l in emp["linhas"]:
            verba, unit = verba_da_linha(l["valor"])
            base = {"empresa": emp["empresa"], "tipo_id": emp["tipo_id"], "id": emp["id"],
                    "codigo": l["codigo"], "funcionario": l["nome"], "verba": verba,
                    "unit": unit, "valor_relacao": round(l["valor"], 2),
                    "arquivo_recibo": rec["arquivo"] if rec else None}
            f = achar_funcionario(l["nome"], rec["funcionarios"]) if rec else None
            if f is not None:
                casados.add(id(f))
            afs = [a for a in afastamentos
                   if norm(a["empresa"]) == norm(emp["empresa"]) and achar_nome(a["funcionario"], l["nome"])]
            if f is None and afs:
                # desligado ou sem recibo na folha, mas com afastamento informado
                f = {"adm": None, "pro_labore": False}
            if f is None or f["pro_labore"]:
                base.update({"dias": None, "devido": None, "diferenca": None,
                             "status": "NÃO", "obs": "Sem recibo"})
                resultado.append(base)
                continue
            uteis, cheio = calcular_dias(f["adm"], afs, ini, fim, feriados)
            if verba == "Reembolso" and cheio:
                dias, obs = DIAS_MES_CHEIO, "mes cheio (acordo)"
            else:
                dias, obs = uteis, "dias uteis"
            devido = round(dias * unit, 2)
            dif = round(l["valor"] - devido, 2)
            base.update({"dias": dias, "devido": devido, "diferenca": dif,
                         "status": "OK" if abs(dif) < 0.01 else "NÃO", "obs": obs})
            resultado.append(base)
    # quem está no recibo (de qualquer empresa) mas não na relação de vale:
    # entra na lista com dias e valor devido, valor na relação R$ 0,00 e status NÃO
    for rec in recibos:
        emp_rec = rec["empresa"] or ""
        for f in rec["funcionarios"].values():
            if id(f) in casados or f["pro_labore"]:
                continue
            afs = [a for a in afastamentos
                   if norm(a["empresa"]) == norm(emp_rec) and achar_nome(a["funcionario"], f["nome"])]
            uteis, cheio = calcular_dias(f["adm"], afs, ini, fim, feriados)
            if cheio:
                dias, obs = DIAS_MES_CHEIO, "mes cheio (acordo)"
            else:
                dias, obs = uteis, "dias uteis"
            # nem todo empregado recebe vale/diária (administrativo, empresas que não pagam):
            # não inventa valor devido, só aponta para conferência
            resultado.append({
                "empresa": emp_rec, "tipo_id": rec["tipo_id"], "id": rec["id"],
                "codigo": f["codigo"], "funcionario": f["nome"], "verba": "-",
                "unit": None, "valor_relacao": 0.0, "arquivo_recibo": rec["arquivo"],
                "dias": dias, "devido": None, "diferenca": None, "status": "VERIFICAR",
                "obs": "Está na folha e não está na relação de vale; conferir se deveria receber (" + obs + ")",
            })
    return resultado


# ---------------------------------------------------------------- recibos PDF
def gerar_recibos_zip(linhas, competencia, recibos_pdfs_info=None):
    """Gera um PDF por empresa (3 recibos por A4, no layout do modelo DEG VA 10.2026) e devolve bytes de um ZIP."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    from reportlab.platypus import Paragraph
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.enums import TA_JUSTIFY
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    import os

    fonte = "Helvetica"                      # mesmas medidas da Arial
    for cand in [r"C:\Windows\Fonts\arial.ttf", "/usr/share/fonts/truetype/msttcorefonts/Arial.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]:
        if os.path.exists(cand):
            try:
                pdfmetrics.registerFont(TTFont("ArialRec", cand)); fonte = "ArialRec"; break
            except Exception:
                continue

    def brl(v):
        return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

    def unit_txt(v):
        return str(int(v)) if float(v).is_integer() else brl(v)

    ini, fim = _competencia(competencia)
    periodo = f"{ini.strftime('%d/%m/%Y')} a {fim.strftime('%d/%m/%Y')}"
    W, H = A4
    # medidas tiradas do modelo (pontos, a partir do topo da página)
    BOX_X0, BOX_X1, BOX_H, PASSO, TOPO = 7.3, 556.7, 208.6, 210.8, 2.2
    corpo = ParagraphStyle("b", fontName=fonte, fontSize=10.9, leading=12.55, alignment=TA_JUSTIFY)

    def recibo(c, y0, emp, cod, nome, dias, unit, valor, verba):
        top = lambda d: H - (y0 + d)          # converte "distância do topo da caixa" para y do PDF
        c.setLineWidth(0.72)
        c.rect(BOX_X0, top(BOX_H), BOX_X1 - BOX_X0, BOX_H)
        cx = (BOX_X0 + BOX_X1) / 2
        if verba == "Vale":
            cab, rotulo = "* * * RECIBO DE VALE ALIMENTAÇÃO * * *", "Vale Alimentação"
        else:
            cab, rotulo = "* * * RECIBO DE REEMBOLSO DE ALIMENTAÇÃO * * *", "Reembolso de despesas para Alimentação"
        c.setFont(fonte, 10.9)
        c.drawCentredString(cx, top(19.9 + 8.4), cab)
        tipo, idnum = emp["tipo_id"] or "CNPJ", emp["id"] or ""
        txt = (f"Recebi da Empresa {emp['empresa']}, {tipo} {idnum}, a importancia de R$ {brl(valor)} "
               f"ref. ao {rotulo}, conforme cláusula especificada em C.C.T. do Sind. dos Cond. de Veiculos e "
               f"Trabalhadores em Transp. Rodov. de Cargas de Joinville, ref. ao periodo de {periodo}, "
               f"conforme discriminacao abaixo:")
        # quebras fixas como no modelo; justifica as 3 primeiras linhas
        L = [f"Recebi da Empresa {emp['empresa']}, {tipo} {idnum}, a importancia de R$ {brl(valor)}",
             f"ref. ao {rotulo}, conforme cláusula especificada em C.C.T. do Sind.",
             "dos Cond. de Veiculos e Trabalhadores em Transp. Rodov. de Cargas de Joinville, ref. ao periodo de",
             f"{periodo}, conforme discriminacao abaixo:"]
        larg = 541.3 - 23.8
        if any(pdfmetrics.stringWidth(x, fonte, 10.9) > larg for x in L):
            p = Paragraph(txt, corpo)            # nome muito longo: deixa o texto quebrar sozinho
            _, ph = p.wrap(larg, 200)
            p.drawOn(c, 23.8, top(50.2) - ph + 2)
        else:
            for k, linha in enumerate(L):
                y = top(50.2 + 8.4 + k * 12.55)
                t = c.beginText(23.8, y); t.setFont(fonte, 10.9)
                n = linha.count(" ")
                if k < 3 and n:
                    t.setWordSpace((larg - pdfmetrics.stringWidth(linha, fonte, 10.9)) / n)
                t.textLine(linha); c.saveState(); c.drawText(t); c.restoreState()
        c.setFont(fonte, 8.9)
        for xc, h, v in ((214.6, "QTDE", str(dias)), (270.5, "VLR.UNITÁRIO", unit_txt(unit)),
                         (339.7, "VALOR TOTAL", brl(valor))):
            c.drawCentredString(xc, top(122.9 + 6.9), h)
            c.drawCentredString(xc, top(136.3 + 6.9), v)
        c.line(161.8, top(179.7), 403.1, top(179.7))
        c.setFont(fonte, 10.9)
        c.drawCentredString(cx, top(183.9 + 8.4), f"{cod} - {nome.upper()}")

    # O recibo sai com o valor da RELAÇÃO do Domínio (o que é pago de fato).
    # O cálculo do painel (devido/dias) serve só para apontar diferença na tela.
    grupos = defaultdict(list)
    for l in linhas:
        v, u = l.get("valor_relacao") or 0, l.get("unit")
        if v <= 0 or not u:
            continue
        grupos[l["empresa"]].append(dict(l, devido=v, dias=int(round(v / u))))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for empresa, itens in grupos.items():
            pdf_buf = io.BytesIO()
            c = canvas.Canvas(pdf_buf, pagesize=A4)
            emp = {"empresa": empresa, "tipo_id": itens[0]["tipo_id"], "id": itens[0]["id"]}
            for i, l in enumerate(itens):
                if i and i % 3 == 0:
                    c.showPage()
                recibo(c, TOPO + (i % 3) * PASSO, emp, l["codigo"], l["funcionario"], l["dias"], l["unit"], l["devido"], l["verba"])
            c.save()
            ce = itens[0].get("cod_empresa")
            nome = (f"{int(ce):02d} - {empresa.upper()} - VA {competencia.replace('/', '.')}.pdf" if ce
                    else f"{empresa.upper()} - RECIBOS {competencia.replace('/', '.')}.pdf")
            z.writestr(nome, pdf_buf.getvalue())
    return buf.getvalue(), len(grupos)


def gerar_planilha(linhas, competencia):
    """Lista completa da conciliação em Excel (todas as linhas, sem filtro)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Conferência"
    cab = ["Empresa", "CNPJ/CEI", "Código", "Funcionário", "Verba", "Dias devidos",
           "Valor devido (R$)", "Valor na relação (R$)", "Diferença (R$)", "OK / NÃO",
           "Observação", "Recibo (arquivo)"]
    ws.append(cab)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F3A5F")
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 32

    red = PatternFill("solid", fgColor="F8D7DA")
    green = PatternFill("solid", fgColor="D8F0DC")
    for l in linhas:
        ws.append([
            l["empresa"], l.get("id") or "", l["codigo"], l["funcionario"], l["verba"],
            l["dias"], l["devido"], l["valor_relacao"], l["diferenca"], l["status"],
            l.get("obs") or "", l.get("arquivo_recibo") or "",
        ])
        r = ws.max_row
        for col in (7, 8, 9):
            ws.cell(r, col).number_format = '#,##0.00'
        ws.cell(r, 10).fill = green if l["status"] == "OK" else red

    widths = [34, 20, 9, 34, 16, 13, 18, 22, 16, 11, 40, 50]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------------------
# Fonte única: EXTRATO ANALÍTICO do Domínio (rubrica 203 = o que é pago)
# ----------------------------------------------------------------------------
RX_OCORR = re.compile(r"FALTA|FERIAS|ABONO|AFAST|MATERNIDADE|APOSENT|DOENCA|SALDO DE SALARIO|RESCIS|LICENCA", re.I)


def linhas_do_extrato(extratos, competencia):
    """extratos: lista de dicts do extrato_dominio.ler_extrato.
    Devolve uma linha por empregado com 203 (vai para recibo) e linhas de alerta."""
    ini, fim = _competencia(competencia)
    mmaaaa = ini.strftime("%m/%Y")
    out = []
    for e in extratos:
        if (e.get("calculo") or "Folha Mensal").strip() != "Folha Mensal":
            continue    # extrato de Adiantamento 13º, 13º, Complementar etc.: a 203 só existe na Folha Mensal
        nome_emp, cod_emp = e.get("nome", ""), e.get("codigo")
        base = {"cod_empresa": cod_emp, "empresa": nome_emp, "tipo_id": e.get("tipo_id") or "CNPJ", "id": e.get("cnpj") or ""}
        paga = any(r["cod"] == 203 and r["valor"] for p in e["empregados"] for r in p["rubricas"])
        if e.get("competencia") and e["competencia"] != mmaaaa:
            out.append(dict(base, codigo="", funcionario="(arquivo)", situacao="", verba="-", unit=None, dias=None,
                            valor=None, status="VERIFICAR", obs=f"Extrato é da competência {e['competencia']}, não {mmaaaa}"))
        for p in e["empregados"]:
            if p["tipo"] == "contribuinte":
                continue
            v = round(sum(r["valor"] for r in p["rubricas"] if r["cod"] == 203), 2)
            sit = (p.get("situacao") or "").strip()
            ativo = sit.lower() == "trabalhando"
            ocorr = sorted({r["desc"] for r in p["rubricas"] if RX_OCORR.search(r["desc"]) and r["valor"]})
            adm_mes = (p.get("admissao") or "")[3:] == mmaaaa
            linha = dict(base, codigo=p["cod"], funcionario=p["nome"], situacao=sit)
            if not v:
                if paga and ativo and not ocorr:
                    out.append(dict(linha, verba="-", unit=None, dias=None, valor=None, status="VERIFICAR",
                                    obs="Trabalhando, sem 203, e colegas da empresa recebem" + (" (admitido no mês)" if adm_mes else "")))
                continue
            verba, unit = verba_da_linha(v)
            dias = v / unit
            if "demit" in sit.lower():
                # quem saiu não recebe diária do mês seguinte: não gera recibo, só avisa
                out.append(dict(linha, verba=verba, unit=unit, dias=None, valor=None, status="VERIFICAR",
                                obs=f"Demitido com 203 de R$ {v:,.2f} lançada: NÃO gera recibo; tirar a 203 no Domínio"
                                    .replace(",", "X").replace(".", ",").replace("X", ".")))
                continue
            obs, status = [], "OK"
            if abs(dias - round(dias)) > 0.001:
                obs.append(f"valor não fecha dias inteiros ({dias:.2f})"); status = "VERIFICAR"
            if not ativo:
                obs.append(f"situação: {sit}"); status = "VERIFICAR"
            if ocorr and round(dias) >= 26:
                obs.append("26 dias com ocorrência no mês: " + ", ".join(ocorr[:3])); status = "VERIFICAR"
            if adm_mes:
                obs.append(f"admitido em {p['admissao']}")
            out.append(dict(linha, verba=verba, unit=unit, dias=int(round(dias)), valor=v, status=status,
                            valor_relacao=v, obs="; ".join(obs)))
    return out


def planilha_extrato(linhas, competencia):
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "VA " + competencia.replace("/", ".")
    cols = ["cod_empresa", "empresa", "codigo", "funcionario", "situacao", "verba", "dias", "valor", "status", "obs"]
    ws.append(cols)
    for l in linhas:
        ws.append([l.get(c) for c in cols])
    b = io.BytesIO(); wb.save(b); return b.getvalue()
