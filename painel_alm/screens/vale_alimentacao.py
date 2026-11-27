import streamlit as st
import sys
import os
import io
import datetime as dt
import pandas as pd

sys.path.append(os.path.join(os.path.dirname(__file__), '..', 'lib'))
import importlib
import vale_calc as V
import extrato_dominio as X
V = importlib.reload(V)   # pega alterações da lib sem precisar reiniciar o painel
X = importlib.reload(X)

st.title("🍽️ Reembolso das Despesas Diárias")
st.caption(
    "Suba os extratos analíticos do mês (Domínio). O recibo sai com o valor da rubrica 203 de cada "
    "empregado, que é o que está sendo pago. Afastado sem 203 não gera recibo. Nada é salvo."
)

competencia = st.text_input("Competência", value=dt.date.today().strftime("%m/%Y"),
                            help="mês/ano, ex.: 11/2026", key="va_comp3")
try:
    mes, ano = (int(x) for x in competencia.split("/"))
except Exception:
    st.error("Confira a competência (mm/aaaa).")
    st.stop()

ext_files = st.file_uploader("Extratos analíticos (PDF do Domínio, um por empresa)", type="pdf",
                             accept_multiple_files=True, key="va_ext")

if st.button("Ler extratos", type="primary", disabled=not ext_files):
    extratos, erros = [], []
    for f in ext_files:
        try:
            if f.size:
                extratos.append(X.ler_extrato(io.BytesIO(f.getvalue())))
            else:
                erros.append(f"{f.name}: arquivo vazio")
        except Exception as e:
            erros.append(f"{f.name}: {e}")
    st.session_state["va_linhas"] = V.linhas_do_extrato(extratos, competencia)
    st.session_state["va_erros"] = erros
    st.session_state.pop("vale_zip", None)

for e in st.session_state.get("va_erros", []):
    st.warning(e)

linhas = st.session_state.get("va_linhas")
if linhas:
    df = pd.DataFrame(linhas)
    rec = df[df["valor"].notna()]
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Empresas", rec["empresa"].nunique())
    m2.metric("Recibos", len(rec))
    m3.metric("Total (R$)", f"{rec['valor'].sum():,.2f}".replace(",", "X").replace(".", ",").replace("X", "."))
    m4.metric("VERIFICAR", int((df["status"] == "VERIFICAR").sum()))

    filtro = st.radio("Mostrar", ["Todos", "Só VERIFICAR", "Só OK"], horizontal=True, key="va_filtro3")
    emp = st.selectbox("Empresa", ["Todas"] + sorted(df["empresa"].unique()), key="va_emp3")
    v = df.copy()
    if filtro == "Só VERIFICAR":
        v = v[v["status"] == "VERIFICAR"]
    elif filtro == "Só OK":
        v = v[v["status"] == "OK"]
    if emp != "Todas":
        v = v[v["empresa"] == emp]
    st.dataframe(v[["cod_empresa", "empresa", "codigo", "funcionario", "situacao", "verba", "dias", "valor", "status", "obs"]]
                 .rename(columns={"cod_empresa": "cód.", "valor": "valor (R$)"}), hide_index=True)

    st.download_button("Baixar lista (Excel)", data=V.planilha_extrato(linhas, competencia),
                       file_name=f"VA {competencia.replace('/', '.')}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    st.subheader("Recibos")
    if st.button("Gerar recibos (ZIP com um PDF por empresa)"):
        st.session_state["vale_zip"] = V.gerar_recibos_zip([l for l in linhas if l.get("valor")], competencia)
    if st.session_state.get("vale_zip"):
        data, n = st.session_state["vale_zip"]
        st.download_button(f"Baixar recibos ({n} empresas)", data=data,
                           file_name=f"Recibos VA {competencia.replace('/', '.')}.zip", mime="application/zip")
