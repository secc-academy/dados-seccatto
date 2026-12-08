"""Painel das estatais federais de controle direto.

Baixa os dados abertos da Secretaria de Coordenação e Governança das Empresas
Estatais (SEST) e a série histórica do Resultado do Tesouro Nacional, calcula o
saldo de cada empresa para a União (dividendos menos subvenções e aportes) e grava
site/data/estatais.json. Se alguma checagem falhar, o programa para e nada é
publicado.

Uso:
  python pipeline/estatais.py            baixa as fontes e recalcula
  python pipeline/estatais.py --local D  usa os arquivos já baixados na pasta D
"""
import io, json, re, sys, zipfile, datetime, pathlib, urllib.request
import pandas as pd

RAIZ = pathlib.Path(__file__).resolve().parents[1]
SAIDA = RAIZ / "site" / "data" / "estatais.json"
UA = {"User-Agent": "Mozilla/5.0 (dados.seccatto.com; atualizacao automatica)"}
SEST = "https://www.gov.br/gestao/pt-br/assuntos/estatais/transparencia/"
FONTES = {
    "sestdadosfinanceiros.zip": SEST + "sestdadosfinanceiros.zip",
    "sestidentificacao.zip": SEST + "sestidentificacao.zip",
    "sestpdg.zip": SEST + "sestpdg.zip",
}
RTN_PAGINA = "https://www.tesourotransparente.gov.br/publicacoes/boletim-resultado-do-tesouro-nacional-rtn/"
# IPCA mensal (IBGE), série 433 do Sistema Gerenciador de Séries Temporais do Banco Central.
IPCA_URL = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.433/dados?formato=json&dataInicial=01/01/2010"
IPCA_PAGINA = "https://www3.bcb.gov.br/sgspub/consultarvalores/telaCvsSelecionarSeries.paint?codigo=433"
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]
FLUXOS = ["lucro", "dividendo", "dividendo_uniao", "subvencao", "aporte"]   # corrigidos pela média do IPCA do ano
ESTOQUES = ["pl", "ativo"]                                                  # corrigidos pelo IPCA de dezembro

# Código do Resultado do Tesouro Nacional (tabela 2.2) para as empresas que o Tesouro abre.
RTN_EMPRESAS = {"Banco do Brasil": "BB", "BNB": "BNB", "BNDES": "BNDES", "Caixa Econ": "CAIXA",
                "Correios": "ECT", "Eletrobr": "ELETROBRAS", "Petrobras": "PETROBRAS"}
# Rubricas da SEST: o código mudou de padrão em 2025; por isso há dois por item.
RUBRICAS = {"pl": ["250000", "130000000"], "lucro": ["500000", "289900000"], "ativo": ["199999", "110000000"],
            "subvencao": ["407000", "260100000"], "dividendo_uniao": ["400411", "311110", "330022010"]}


def baixa(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=180) as r:
        return r.read()


def url_rtn():
    html = baixa(RTN_PAGINA).decode("utf-8", "ignore")
    m = re.search(r'href="(https://thot-arquivos\.tesouro\.gov\.br/publicacao-anexo/\d+)"[^>]*>\s*serie_historica[^<]*\.xlsx', html)
    if not m:
        m = re.search(r'serie_historica[^<]*\.xlsx.{0,400}?(https://thot-arquivos\.tesouro\.gov\.br/publicacao-anexo/\d+)', html, re.S)
    if not m:
        raise SystemExit("Checagem: link da série histórica do Tesouro não encontrado na página do boletim.")
    return m.group(1)


def le_csv(conteudo_zip, nome):
    z = zipfile.ZipFile(io.BytesIO(conteudo_zip))
    alvo = next(n for n in z.namelist() if n.endswith(nome))
    bruto = z.read(alvo)
    try:
        texto = bruto.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = bruto.decode("latin1")
    sep = ";" if texto[:2000].count(";") > texto[:2000].count(",") else ","
    return pd.read_csv(io.StringIO(texto), sep=sep, dtype=str)


def numero(serie):
    return pd.to_numeric(serie.str.replace(".", "", regex=False).str.replace(",", ".", regex=False), errors="coerce")


def dividendos_tesouro(xlsx):
    d = pd.read_excel(io.BytesIO(xlsx), sheet_name="2.2", header=None)
    h = next(i for i in range(12) if str(d.iloc[i, 0]).startswith("Discrim"))
    anos = [int(str(v)[:4]) for v in d.iloc[h, 1:]]
    linhas = {}
    for i in range(h + 1, len(d)):
        rot = str(d.iloc[i, 0])
        if "Dividendos e Participa" in rot and "total" not in linhas:
            linhas["total"] = i
            continue
        if "total" in linhas and i <= linhas["total"] + 12:
            for chave, sigla in RTN_EMPRESAS.items():
                if chave in rot and sigla not in linhas:
                    linhas[sigla] = i
    if len(linhas) < len(RTN_EMPRESAS) + 1:
        raise SystemExit(f"Checagem: tabela 2.2 do Tesouro mudou de formato (achei {sorted(linhas)}).")
    out = {}
    for sigla, i in linhas.items():
        out[sigla] = {a: round(float(v) / 1e3, 3) for a, v in zip(anos, pd.to_numeric(d.iloc[i, 1:], errors="coerce")) if pd.notna(v)}
    return out


def fatores_ipca(conteudo_json):
    """Fatores para levar valores de cada ano ao último mês do IPCA divulgado."""
    s = pd.Series({pd.Period(f"{x['data'][6:10]}-{x['data'][3:5]}", "M"): float(x["valor"])
                   for x in json.loads(conteudo_json)}).sort_index()
    idx = (1 + s / 100).cumprod()
    base = idx.index[-1]
    media = idx.groupby(idx.index.year).mean()
    meses = idx.groupby(idx.index.year).size()
    dez = idx[idx.index.month == 12]
    dez.index = dez.index.year
    return {"base": base, "meses": meses, "media": idx.iloc[-1] / media, "dezembro": idx.iloc[-1] / dez}


def calcula(fontes, xlsx_rtn, url_rtn_usada, json_ipca):
    ident = le_csv(fontes["sestidentificacao.zip"], "empresas-ativas.csv")
    inat = le_csv(fontes["sestidentificacao.zip"], "empresas-inativas.csv")
    cad = pd.concat([ident.assign(situacao="ativa"), inat.assign(situacao="inativa")])
    dem = le_csv(fontes["sestdadosfinanceiros.zip"], "demonstracoes.csv")
    dem = dem[dem.periodicidade == "Anual"].copy()
    dem["v"] = numero(dem.valor) / 1e9
    dem["ano"] = dem.exercicio.astype(int)
    partes = [dem[dem.rubrica_codigo.isin(c)].groupby(["codigo_siest", "ano"]).v.first().rename(k) for k, c in RUBRICAS.items()]
    f = pd.concat(partes, axis=1).reset_index()
    pdg = le_csv(fontes["sestpdg.zip"], "sest-pdg.csv")
    ap = pdg[pdg.rubrica_codigo == "1100010100"].copy()
    ap["aporte"] = numero(ap["realiz. ate dez"]) / 1e9
    ap["ano"] = ap.exercicio.astype(int)
    f = f.merge(ap.groupby(["codigo_siest", "ano"]).aporte.sum().reset_index(), how="left", on=["codigo_siest", "ano"])
    f = f.merge(cad[["codigo_siest", "sigla", "nome", "dependencia", "controle_acionario", "situacao", "setor"]], on="codigo_siest", how="left")
    f = f[f.controle_acionario == "Controle direto"].copy()

    div = dividendos_tesouro(xlsx_rtn)
    f["dividendo"] = [div.get(s, {}).get(a) for s, a in zip(f.sigla, f.ano)]
    f["fonte_dividendo"] = f.dividendo.notna().map({True: "Tesouro Nacional", False: "SEST"})
    f["dividendo"] = f.dividendo.fillna(-f.dividendo_uniao).fillna(0.0)
    f[["subvencao", "aporte"]] = f[["subvencao", "aporte"]].fillna(0.0)
    f["saldo"] = f.dividendo - f.subvencao - f.aporte

    ano_fim = int(f.ano.max())
    completos = f.groupby("ano").codigo_siest.nunique()
    ano_fim = int(completos[completos >= 0.8 * completos.max()].index.max())
    f = f[f.ano <= ano_fim]

    # Checagens: o programa para se algo parecer errado, e nada é publicado.
    erros = []
    if f.empty:
        erros.append("nenhuma empresa de controle direto encontrada")
    if not 30 <= f[f.ano == ano_fim].sigla.nunique() <= 80:
        erros.append(f"número de empresas em {ano_fim} fora do esperado: {f[f.ano == ano_fim].sigla.nunique()}")
    if (f.subvencao < 0).any() or (f.aporte < 0).any():
        erros.append("subvenção ou aporte negativo")
    tot = div["total"].get(ano_fim)
    if tot is None or not 0 <= tot <= 500:
        erros.append(f"dividendos totais do Tesouro fora do esperado em {ano_fim}: {tot}")
    # Valores reais: todos os números vão para reais do último mês do IPCA divulgado.
    ip = fatores_ipca(json_ipca)
    anos = sorted(int(a) for a in f.ano.unique())
    hoje = pd.Period(datetime.date.today(), "M")
    if (hoje - ip["base"]).n > 3:
        erros.append(f"último IPCA disponível é de {ip['base']}, mais de três meses atrás")
    for a in anos:
        if ip["meses"].get(a, 0) < 12 or a not in ip["dezembro"].index:
            erros.append(f"IPCA incompleto em {a}")
        elif not 1.0 <= ip["media"][a] <= 3.0 or not 0.95 <= ip["dezembro"][a] <= 3.0:
            erros.append(f"fator do IPCA fora do esperado em {a}: {ip['media'][a]:.3f}")
    if erros:
        raise SystemExit("Checagem falhou: " + "; ".join(erros))
    f_media = f.ano.map(ip["media"])
    f_dez = f.ano.map(ip["dezembro"])
    for c in FLUXOS:
        f[c] = f[c] * f_media
    for c in ESTOQUES:
        f[c] = f[c] * f_dez
    f["saldo"] = f.dividendo - f.subvencao - f.aporte
    base_texto = f"{MESES[ip['base'].month - 1]} de {ip['base'].year}"

    # Totais por ano: soma das empresas de controle direto (o total do Tesouro inclui participações fora desse grupo).
    serie = []
    for a in anos:
        x = f[f.ano == a]
        serie.append({"ano": int(a), "dividendos": round(float(x.dividendo.sum()), 2), "subvencoes": round(float(x.subvencao.sum()), 2),
                      "aportes": round(float(x.aporte.sum()), 2), "saldo": round(float(x.saldo.sum()), 2)})
    empresas = []
    for (sig, nome), g in f.groupby(["sigla", "nome"]):
        g = g.sort_values("ano")
        empresas.append({
            "sigla": sig, "nome": re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f-\x9f]", "-", str(nome))).strip(), "dependente": str(g.dependencia.iloc[-1]).startswith("Dependente"),
            "situacao": g.situacao.iloc[-1], "setor": g.setor.iloc[-1],
            "saldo_periodo": round(float(g.saldo.sum()), 2), "dividendos_periodo": round(float(g.dividendo.sum()), 2),
            "subvencoes_periodo": round(float(g.subvencao.sum()), 2), "aportes_periodo": round(float(g.aporte.sum()), 2),
            "anos": [{"ano": int(r.ano), "pl": None if pd.isna(r.pl) else round(r.pl, 3), "lucro": None if pd.isna(r.lucro) else round(r.lucro, 3),
                      "ativo": None if pd.isna(r.ativo) else round(r.ativo, 3), "dividendo": round(r.dividendo, 3),
                      "fonte_dividendo": r.fonte_dividendo, "subvencao": round(r.subvencao, 3), "aporte": round(r.aporte, 3),
                      "saldo": round(r.saldo, 3)} for r in g.itertuples()]})
    empresas.sort(key=lambda e: -e["saldo_periodo"])
    return {
        "atualizado_em": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3))).strftime("%Y-%m-%d %H:%M"),
        "ano_inicial": int(anos[0]), "ano_final": ano_fim, "serie": serie, "empresas": empresas,
        "valores": {"tipo": "reais", "indice": "IPCA", "base": str(ip["base"]), "base_texto": base_texto,
                    "fator_media_anual": {int(a): round(float(ip["media"][a]), 4) for a in anos},
                    "fator_dezembro": {int(a): round(float(ip["dezembro"][a]), 4) for a in anos}},
        "dividendos_por_empresa_tesouro_nominal": {k: v for k, v in div.items() if k != "total"},
        "fontes": [
            {"nome": "Secretaria de Coordenação e Governança das Empresas Estatais, dados abertos (balanços, Programa de Dispêndios Globais e cadastro)", "url": SEST + "dados-abertos"},
            {"nome": "Tesouro Nacional, Resultado do Tesouro Nacional, série histórica, tabela 2.2", "url": url_rtn_usada},
            {"nome": "IBGE, Índice Nacional de Preços ao Consumidor Amplo (IPCA), série 433 do Sistema Gerenciador de Séries Temporais do Banco Central", "url": IPCA_PAGINA},
        ],
        "nota": f"Saldo = dividendos pagos à União menos subvenções e aportes recebidos do Tesouro. Valores em R$ bilhões de {base_texto}, "
                "corrigidos pelo IPCA (Índice Nacional de Preços ao Consumidor Amplo, do IBGE): dividendos, subvenções, aportes e lucro pela média do índice no ano; "
                "patrimônio líquido pelo índice de dezembro. Os totais por ano somam as empresas de controle direto. "
                "Os dividendos de Banco do Brasil, Banco do Nordeste, BNDES, Caixa, Correios, Eletrobras e Petrobras vêm do Tesouro; "
                "os das demais vêm dos balanços enviados à Secretaria de Coordenação e Governança das Empresas Estatais (SEST), que só os separam por acionista de 2020 em diante.",
    }


def main():
    if "--local" in sys.argv:
        pasta = pathlib.Path(sys.argv[sys.argv.index("--local") + 1])
        fontes = {n: (pasta / n).read_bytes() for n in FONTES}
        rtn = next(pasta.glob("*serie_historica*.xlsx")).read_bytes()
        url = RTN_PAGINA
        ipca = (pasta / "ipca_bcb_433.json").read_bytes()
    else:
        fontes = {n: baixa(u) for n, u in FONTES.items()}
        url = url_rtn()
        rtn = baixa(url)
        ipca = baixa(IPCA_URL)
    dados = calcula(fontes, rtn, url, ipca)
    SAIDA.parent.mkdir(parents=True, exist_ok=True)
    SAIDA.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"OK: {len(dados['empresas'])} empresas, {dados['ano_inicial']} a {dados['ano_final']}, gravado em {SAIDA}")


if __name__ == "__main__":
    main()
