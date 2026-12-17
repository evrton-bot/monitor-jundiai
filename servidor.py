#!/usr/bin/env python3
"""
Monitor de chuvas e rios de Jundiaí - coletor e servidor do painel.

Usa só a biblioteca padrão do Python 3.9+ (nada para instalar).
Rodar:   python servidor.py
Abrir:   http://localhost:8080

A cada N minutos (config.json -> intervalo_min) busca:
  - CEMADEN: acumulados dos pluviômetros (mesmo dado do Mapa Interativo, sem cadastro)
  - ANA Telemetria: nível (cota), vazão e chuva de estações telemétricas próximas
  - INMET: avisos meteorológicos ativos
  - Open-Meteo: previsão de chuva hora a hora
e entrega tudo junto em /api/dados para o painel (web/index.html).
Também grava historico_chuva.csv e historico_rios.csv.
"""
import csv
import shutil
import subprocess
import json
import math
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

PASTA = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(PASTA, "web")
BRT = timezone(timedelta(hours=-3))  # horário de Brasília (sem horário de verão)

with open(os.path.join(PASTA, "config.json"), encoding="utf-8") as f:
    CFG = json.load(f)

ESTADO = {"dados": None, "trava": threading.Lock()}
CACHE_ANA = {"em": 0.0, "estacoes": []}
SERIE_RIOS = {}  # codigo -> lista [(iso, nivel_cm)]


# ---------------------------------------------------------------- utilidades
NAVEGADOR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json, text/javascript, text/xml, */*; q=0.01",
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}


def _decodificar(dados, charset=None):
    for cs in (charset, "utf-8", "latin-1"):
        if not cs:
            continue
        try:
            return dados.decode(cs)
        except (UnicodeDecodeError, LookupError):
            pass
    return dados.decode("utf-8", "replace")


def _via_curl(url, timeout, extra):
    """Plano B: usa o curl do sistema (vem no Windows 10/11), que tem outra
    'impressão digital' de conexão e costuma passar onde o Python é recusado."""
    exe = shutil.which("curl") or shutil.which("curl.exe")
    if not exe:
        raise OSError("curl não encontrado")
    cmd = [exe, "-sS", "-L", "--compressed", "--max-time", str(int(timeout)), "-A", NAVEGADOR["User-Agent"]]
    for k, v in {**extra}.items():
        cmd += ["-H", f"{k}: {v}"]
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True, timeout=timeout + 10)
    if r.returncode != 0 or not r.stdout:
        raise OSError("curl: " + _decodificar(r.stderr).strip()[:150])
    return _decodificar(r.stdout)


def baixar(url, timeout=30, referer=None, tentativas=2):
    cab = dict(NAVEGADOR)
    if referer:
        cab["Referer"] = referer
    erro = None
    for i in range(tentativas):
        try:
            req = urllib.request.Request(url, headers=cab)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return _decodificar(r.read(), r.headers.get_content_charset())
        except Exception as e:
            erro = e
            time.sleep(1 + i)
    try:
        return _via_curl(url, timeout, {"Referer": referer} if referer else {})
    except Exception as e2:
        raise OSError(f"{erro} | plano B: {e2}")


def normalizar(txt):
    txt = unicodedata.normalize("NFKD", str(txt or "")).encode("ascii", "ignore").decode()
    return txt.upper().strip()


def num(v):
    if v is None:
        return None
    s = str(v).strip().replace(",", ".")
    if s in ("", "-", "--", "*", "null", "None"):
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    return n if math.isfinite(n) else None


def dist_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def agora_iso():
    return datetime.now(BRT).isoformat(timespec="seconds")


def pegar(d, *chaves):
    for k in chaves:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


# ---------------------------------------------------------------- CEMADEN
CEMADEN_URLS = [
    "https://resources.cemaden.gov.br/graficos/interativo/getJson2.php?uf={uf}",
]
CEMADEN_REFERER = "https://mapainterativo.cemaden.gov.br/"


def hora_cemaden(txt):
    # vem como "15/12/26 17:40" em UTC
    m = re.search(r"(\d{2})/(\d{2})/(\d{2,4})\s+(\d{2}):(\d{2})", str(txt or ""))
    if not m:
        return None
    ano = int(m.group(3))
    ano = ano + 2000 if ano < 100 else ano
    dt = datetime(ano, int(m.group(2)), int(m.group(1)), int(m.group(4)), int(m.group(5)), tzinfo=timezone.utc)
    return dt.astimezone(BRT).isoformat(timespec="minutes")


def coletar_cemaden():
    linhas, erros = None, []
    for modelo in CEMADEN_URLS:
        url = modelo.format(uf=CFG["uf"])
        try:
            bruto = json.loads(baixar(url, timeout=40, referer=CEMADEN_REFERER))
            linhas = bruto if isinstance(bruto, list) else next((v for v in bruto.values() if isinstance(v, list)), None)
            if linhas is not None:
                break
            erros.append(urllib.parse.urlparse(url).netloc + ": formato inesperado")
        except Exception as e:
            erros.append(urllib.parse.urlparse(url).scheme + "://" + urllib.parse.urlparse(url).netloc + ": " + str(e)[:120])
    if linhas is None:
        raise OSError(" ; ".join(erros))
    nomes = {normalizar(n) for n in CFG.get("cemaden_municipios", [])}
    ibges = {str(c) for c in CFG.get("cemaden_codibge", [])}
    c = CFG["centro"]
    saida = []
    for l in linhas:
        cidade = normalizar(l.get("cidade"))
        lat = num(pegar(l, "latitude", "lat"))
        lon = num(pegar(l, "longitude", "lon", "lng"))
        perto = lat is not None and lon is not None and dist_km(c["lat"], c["lon"], lat, lon) <= CFG["raio_km"]
        if not (cidade in nomes or str(l.get("codibge", "")) in ibges or perto):
            continue
        saida.append({
            "id": str(pegar(l, "idestacao", "codestacao") or l.get("nomeestacao")),
            "nome": str(l.get("nomeestacao") or "Pluviômetro"),
            "cidade": str(l.get("cidade") or ""),
            "fonte": "CEMADEN",
            "lat": lat, "lon": lon,
            "mm1h": num(l.get("acc1hr")), "mm6h": num(l.get("acc6hr")),
            "mm24h": num(l.get("acc24hr")), "mm72h": num(l.get("acc72hr")),
            "observado": hora_cemaden(l.get("datahoraUltimovalor")),
        })
    return saida


# ---------------------------------------------------------------- ANA telemetria
ANA = "https://telemetriaws1.ana.gov.br/ServiceANA.asmx"


def blocos_xml(xml, tag):
    return re.findall(r"<%s[\s>][\s\S]*?</%s>" % (tag, tag), xml)


def campo(bloco, *tags):
    for tag in tags:
        m = re.search(r"<%s>([^<]*)</%s>" % (re.escape(tag), re.escape(tag)), bloco, re.I)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return None


def _estacoes_do_xml(xml, so_perto=True):
    c = CFG["centro"]
    achadas = []
    for b in blocos_xml(xml, "Table"):
        lat = num(campo(b, "Latitude", "Lat"))
        lon = num(campo(b, "Longitude", "Long", "Lon"))
        muni = normalizar(campo(b, "Municipio-UF", "nmMunicipio", "MunicipioNome", "Municipio", "NomeMunicipio"))
        cod = campo(b, "CodEstacao", "Codigo", "codEstacao", "CodigoEstacao")
        if not cod:
            continue
        perto = lat is not None and lon is not None and dist_km(c["lat"], c["lon"], lat, lon) <= CFG["raio_km"]
        if so_perto and not (perto or "JUNDIAI" in muni):
            continue
        achadas.append({
            "codigo": cod.zfill(8) if cod.isdigit() else cod,
            "nome": campo(b, "NomeEstacao", "Nome", "nmEstacao") or cod,
            "rio": campo(b, "NomeRio", "RioNome", "nmRio") or "",
            "lat": lat, "lon": lon,
            "operadora": campo(b, "Operadora", "OperadoraSigla", "Responsavel", "ResponsavelSigla") or "",
        })
    return achadas


def descobrir_estacoes_ana():
    if time.time() - CACHE_ANA["em"] < 24 * 3600 and CACHE_ANA["estacoes"]:
        return CACHE_ANA["estacoes"]
    consultas = [
        # inventário: estações telemétricas no município e ao longo dos rios da cidade
        ANA + "/HidroInventario?" + urllib.parse.urlencode({"codEstDE": "", "codEstATE": "", "tpEst": "", "nmEst": "", "nmRio": "",
            "codSubBacia": "", "codBacia": "", "nmMunicipio": "JUNDIAÍ", "nmEstado": "SÃO PAULO", "sgResp": "", "sgOper": "", "telemetrica": "1"}),
        ANA + "/HidroInventario?" + urllib.parse.urlencode({"codEstDE": "", "codEstATE": "", "tpEst": "", "nmEst": "", "nmRio": "RIO JUNDIAÍ",
            "codSubBacia": "", "codBacia": "", "nmMunicipio": "", "nmEstado": "SÃO PAULO", "sgResp": "", "sgOper": "", "telemetrica": "1"}),
        ANA + "/ListaEstacoesTelemetricas?statusEstacoes=0&origem=0",
    ]
    vistas, erros = {}, []
    for url in consultas:
        try:
            for e in _estacoes_do_xml(baixar(url, timeout=120)):
                vistas.setdefault(e["codigo"], e)
        except Exception as e:
            erros.append(str(e)[:100])
    achadas = list(vistas.values())
    if len(erros) == len(consultas):
        raise OSError("lista de estações da ANA indisponível: " + erros[0])
    CACHE_ANA.update(em=time.time() if achadas else 0, estacoes=achadas, erros=erros)
    return achadas


def hora_ana(txt):
    txt = (txt or "").strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S"):
        try:
            return datetime.strptime(txt[:19], fmt).replace(tzinfo=BRT)
        except ValueError:
            pass
    return None


def coletar_ana():
    estacoes = list(CFG.get("ana_estacoes_fixas") or [])
    if CFG.get("ana_descobrir_automaticamente", True):
        conhecidos = {str(e.get("codigo")) for e in estacoes}
        estacoes += [e for e in descobrir_estacoes_ana() if e["codigo"] not in conhecidos]
    hoje = datetime.now(BRT)
    ini = (hoje - timedelta(days=3)).strftime("%d/%m/%Y")
    fim = hoje.strftime("%d/%m/%Y")
    limites = CFG.get("limites_rio_cm", {})
    rios, chuvas, falhas = [], [], 0
    for e in estacoes:
        cod = str(e["codigo"])
        url = ANA + "/DadosHidrometeorologicos?" + urllib.parse.urlencode(
            {"codEstacao": cod, "dataInicio": ini, "dataFim": fim})
        try:
            xml = baixar(url, timeout=60)
        except Exception:
            falhas += 1
            continue
        leituras = []
        for b in blocos_xml(xml, "DadosHidrometereologicos"):
            t = hora_ana(campo(b, "DataHora"))
            if t:
                leituras.append((t, num(campo(b, "Nivel")), num(campo(b, "Vazao")), num(campo(b, "Chuva"))))
        if not leituras:
            continue
        leituras.sort(key=lambda x: x[0])
        com_nivel = [x for x in leituras if x[1] is not None]
        if com_nivel:
            ult = com_nivel[-1]
            rios.append({
                "codigo": cod, "nome": e.get("nome") or cod, "rio": e.get("rio") or "",
                "fonte": "ANA" + (" / " + e["operadora"] if e.get("operadora") else ""),
                "lat": e.get("lat"), "lon": e.get("lon"),
                "nivel_cm": ult[1], "vazao": ult[2], "observado": ult[0].isoformat(timespec="minutes"),
                "serie": [[x[0].isoformat(timespec="minutes"), x[1]] for x in com_nivel if x[0] >= hoje - timedelta(hours=48)],
                "limites": limites.get(cod) or limites.get("padrao"),
            })
        com_chuva = [x for x in leituras if x[3] is not None]
        if com_chuva:
            fim_t = com_chuva[-1][0]
            soma = lambda h: round(sum(x[3] for x in com_chuva if x[0] > fim_t - timedelta(hours=h)), 1)
            chuvas.append({
                "id": "ANA-" + cod, "nome": e.get("nome") or cod, "cidade": "", "fonte": "ANA",
                "lat": e.get("lat"), "lon": e.get("lon"),
                "mm1h": soma(1), "mm6h": soma(6), "mm24h": soma(24), "mm72h": soma(72),
                "observado": fim_t.isoformat(timespec="minutes"),
            })
    CACHE_ANA["resumo"] = f"{len(estacoes)} estações encontradas, {len(rios)} com nível, {len(chuvas)} com chuva" + (f", {falhas} sem resposta" if falhas else "")
    return rios, chuvas


# ---------------------------------------------------------------- SP Águas (SIBH)
SIBH = "https://apps.spaguas.sp.gov.br/sibh/api/v2/measurements/now"


def _sibh(tipo, horas):
    """tipo 2 = pluviométrico (value = chuva acumulada em 'horas'), tipo 1 = fluviométrico (nível)."""
    fim = datetime.now(BRT)
    url = SIBH + "?" + urllib.parse.urlencode({
        "station_type_id": tipo, "hours": horas, "from_date": fim.strftime("%Y-%m-%dT%H:%M"),
        "show_all": "true", "public": "true", "force": "true"})
    bruto = json.loads(baixar(url, timeout=60, referer="https://cth.daee.sp.gov.br/sibh/"))
    itens = bruto.get("measurements", []) if isinstance(bruto, dict) else bruto
    c = CFG["centro"]
    perto = []
    for it in itens:
        lat, lon = num(it.get("latitude")), num(it.get("longitude"))
        ibge = str(it.get("cod_ibge") or "")
        if (lat is not None and lon is not None and dist_km(c["lat"], c["lon"], lat, lon) <= CFG["raio_km"]) or ibge in CFG.get("cemaden_codibge", []):
            perto.append(it)
    return perto


def _nome(it):
    return str(it.get("station_name") or it.get("name") or it.get("prefix") or "Estação")


def _dono(it):
    d = it.get("station_owner") or it.get("station_owner_name")
    if isinstance(d, dict):
        d = d.get("name") or d.get("sigla")
    return "SP Águas" + (" / " + str(d) if d else "")


def _hora_sibh(it):
    for k in ("date_hour", "date", "datetime", "measurement_date", "last_date", "date_time"):
        v = it.get(k)
        if v:
            return str(v)[:16]
    return None


def coletar_spaguas():
    por_prefixo = {}
    for horas, chave in ((1, "mm1h"), (12, "mm12h"), (24, "mm24h"), (48, "mm48h"), (72, "mm72h")):
        for it in _sibh(2, horas):
            pref = str(it.get("prefix") or it.get("id"))
            p = por_prefixo.setdefault(pref, {
                "id": "SPA-" + pref, "nome": _nome(it),
                "cidade": CFG.get("cidade", "") if str(it.get("cod_ibge") or "") in CFG.get("cemaden_codibge", []) else "",
                "fonte": _dono(it),
                "lat": num(it.get("latitude")), "lon": num(it.get("longitude")),
                "mm1h": None, "mm12h": None, "mm24h": None, "mm48h": None, "mm72h": None, "observado": _hora_sibh(it) or agora_iso()})
            p[chave] = num(it.get("value"))
    pluv = list(por_prefixo.values())

    rios = []
    agora = datetime.now(BRT)
    limites = CFG.get("limites_rio_cm", {})
    for it in _sibh(1, 1):
        # Para réguas, o SIBH manda em "value" a MÉDIA da última hora, em centímetros
        # (confirmado: min <= value <= max). "read_value" é a leitura bruta do sensor e não é usada.
        cm = num(it.get("value"))
        if cm is None:
            continue
        # Postos da Sabesp informam a cota altimétrica (altitude da água, em cm acima do mar),
        # não a altura da régua. Mostramos como cota em metros e o gráfico usa escala própria.
        tipo = "cota" if cm > CFG.get("cota_altimetrica_acima_de_cm", 10000) else "regua"
        pref = str(it.get("prefix") or it.get("id"))
        cod = "SIBH-" + pref
        serie = SERIE_RIOS.setdefault(cod, [])
        serie.append([agora.isoformat(timespec="minutes"), cm])
        corte = (agora - timedelta(hours=48)).isoformat()
        serie[:] = [x for x in serie if x[0] >= corte]
        rios.append({
            "codigo": cod, "nome": _nome(it), "rio": str(it.get("river_name") or it.get("river") or ""),
            "fonte": _dono(it), "tipo": tipo,
            "lat": num(it.get("latitude")), "lon": num(it.get("longitude")),
            "nivel_cm": cm, "min_cm": num(it.get("min_value")), "max_cm": num(it.get("max_value")),
            "vazao": None, "observado": _hora_sibh(it) or agora.isoformat(timespec="minutes"),
            "serie": list(serie), "limites": limites.get(pref) or limites.get(cod) or limites.get("padrao"),
        })
    return pluv, rios


# ---------------------------------------------------------------- INMET avisos
def _texto(v):
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return " ".join(_texto(x) for x in v).strip()
    s = str(v).strip()
    if s.startswith("[") and s.endswith("]"):  # às vezes vem como texto de lista
        try:
            import ast
            return _texto(ast.literal_eval(s))
        except (ValueError, SyntaxError):
            return s.strip("[]'\" ")
    return s


def coletar_inmet():
    bruto = json.loads(baixar("https://apiprevmet3.inmet.gov.br/avisos/ativos"))
    itens = []

    def varrer(x):
        if isinstance(x, dict):
            if any(k in x for k in ("descricao", "aviso", "severidade")):
                itens.append(x)
            else:
                for v in x.values():
                    varrer(v)
        elif isinstance(x, list):
            for v in x:
                varrer(v)

    varrer(bruto)
    alvo = ("3525904", "JUNDIAI")
    avisos = []
    for a in itens:
        texto = normalizar(json.dumps(a, ensure_ascii=False))
        if not any(t in texto for t in alvo):
            continue
        avisos.append({
            "fonte": "INMET",
            "titulo": str(pegar(a, "descricao", "aviso", "evento") or "Aviso INMET"),
            "severidade": str(pegar(a, "severidade", "grau") or ""),
            "inicio": str(pegar(a, "inicio", "data_inicio", "dataInicio") or ""),
            "fim": str(pegar(a, "fim", "data_fim", "dataFim") or ""),
            "riscos": _texto(pegar(a, "riscos", "risco")),
            "instrucoes": _texto(pegar(a, "instrucoes", "instrucao")),
        })
    return avisos


# ---------------------------------------------------------------- CEMADEN alertas oficiais
def coletar_alertas_cemaden():
    bruto = json.loads(baixar("https://painelalertas.cemaden.gov.br/wsAlertas2", timeout=40,
                              referer="https://painelalertas.cemaden.gov.br/"))
    ibges = {str(c) for c in CFG.get("cemaden_codibge", [])}
    saida = []
    for a in bruto.get("alertas", []):
        if str(a.get("codibge")) not in ibges or str(a.get("status")) != "1":
            continue
        try:
            quando = datetime.strptime(str(a.get("ult_atualizacao"))[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BRT)
            if datetime.now(BRT) - quando > timedelta(days=CFG.get("cemaden_alerta_max_dias", 3)):
                continue
        except ValueError:
            pass
        saida.append({
            "fonte": "CEMADEN", "id": f"CEM-{a.get('cod_alerta')}-{a.get('ult_atualizacao')}",
            "titulo": str(a.get("evento") or "Alerta CEMADEN"), "severidade": str(a.get("nivel") or ""),
            "inicio": str(a.get("datahoracriacao") or "")[:16], "fim": "",
            "riscos": f"Alerta emitido pelo CEMADEN para {a.get('municipio', '')}. Atualizado em {str(a.get('ult_atualizacao') or '')[:16]}.",
        })
    return saida


# ---------------------------------------------------------------- Open-Meteo
def coletar_previsao():
    """Previsão do Open-Meteo (melhor combinação de modelos: ECMWF, GFS, ICON etc.): hora a hora e por dia, 7 dias."""
    c = CFG["centro"]
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode({
        "latitude": c["lat"], "longitude": c["lon"],
        "hourly": "precipitation,precipitation_probability,temperature_2m,apparent_temperature,weather_code,"
                  "wind_speed_10m,wind_gusts_10m,wind_direction_10m,is_day",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,precipitation_probability_max",
        "past_days": 1, "forecast_days": 7, "timezone": "America/Sao_Paulo",
    })
    r = json.loads(baixar(url))
    h, d = r["hourly"], r["daily"]
    return {"horas": h["time"], "chuva_mm": h["precipitation"], "prob": h["precipitation_probability"],
            "temp": h["temperature_2m"], "sensacao": h["apparent_temperature"], "codigo": h["weather_code"],
            "vento": h["wind_speed_10m"], "rajada": h["wind_gusts_10m"], "direcao": h["wind_direction_10m"],
            "dia": h["is_day"],
            "dias": {"data": d["time"], "codigo": d["weather_code"], "max": d["temperature_2m_max"],
                     "min": d["temperature_2m_min"], "chuva_mm": d["precipitation_sum"],
                     "prob": d["precipitation_probability_max"]}}


# ---------------------------------------------------------------- histórico de chuva (anos anteriores)
HIST_ARQ = os.path.join(WEB, "historico.json")


def atualizar_historico(forcar=False):
    """Chuva diária desde 2015 (reanálise ERA5 via Open-Meteo), resumida por mês e por ano.
    Refaz no máximo uma vez por dia."""
    if not forcar and os.path.exists(HIST_ARQ) and time.time() - os.path.getmtime(HIST_ARQ) < 20 * 3600:
        return
    c = CFG["centro"]
    ontem = datetime.now(BRT).date() - timedelta(days=1)
    inicio = CFG.get("historico_desde", "2015-01-01")
    url = "https://archive-api.open-meteo.com/v1/archive?" + urllib.parse.urlencode({
        "latitude": c["lat"], "longitude": c["lon"], "start_date": inicio, "end_date": ontem.isoformat(),
        "daily": "precipitation_sum", "timezone": "America/Sao_Paulo"})
    d = json.loads(baixar(url, timeout=120))["daily"]
    meses, dias_chuva, maior_dia = {}, {}, {}
    for dia, mm in zip(d["time"], d["precipitation_sum"]):
        if mm is None:
            continue
        chave = dia[:7]
        meses[chave] = meses.get(chave, 0) + mm
        if mm >= 1:
            dias_chuva[chave] = dias_chuva.get(chave, 0) + 1
        ano = dia[:4]
        if mm > maior_dia.get(ano, ("", 0))[1]:
            maior_dia[ano] = (dia, mm)
    saida = {
        "fonte": "Open-Meteo (reanálise ERA5), ponto central de " + CFG.get("cidade", ""),
        "gerado": agora_iso(), "ate": ontem.isoformat(),
        "meses": [{"mes": k, "mm": round(v, 1), "dias": dias_chuva.get(k, 0)} for k, v in sorted(meses.items())],
        "maior_dia": {a: {"dia": v[0], "mm": round(v[1], 1)} for a, v in sorted(maior_dia.items())},
    }
    with open(HIST_ARQ, "w", encoding="utf-8") as f:
        json.dump(saida, f, ensure_ascii=False)


# ---------------------------------------------------------------- ciclo de coleta
def registrar(fonte, ok, msg=""):
    return {"nome": fonte, "ok": ok, "msg": msg, "em": agora_iso()}


def gravar_historico(pluv, rios):
    def anexar(nome, cab, linhas):
        caminho = os.path.join(PASTA, nome)
        novo = not os.path.exists(caminho)
        with open(caminho, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if novo:
                w.writerow(cab)
            w.writerows(linhas)
    t = agora_iso()
    anexar("historico_chuva.csv", ["coletado", "fonte", "id", "nome", "mm1h", "mm24h", "mm72h", "observado"],
           [[t, p["fonte"], p["id"], p["nome"], p["mm1h"], p["mm24h"], p["mm72h"], p["observado"]] for p in pluv])
    anexar("historico_rios.csv", ["coletado", "codigo", "nome", "rio", "nivel_cm", "vazao", "observado"],
           [[t, r["codigo"], r["nome"], r["rio"], r["nivel_cm"], r["vazao"], r["observado"]] for r in rios])


def coletar():
    fontes, pluv, rios, avisos, prev = [], [], [], [], None
    if CFG.get("cemaden_direto", False):
        try:
            pluv = coletar_cemaden()
            fontes.append(registrar("CEMADEN", True, f"{len(pluv)} pluviômetros"))
        except Exception as e:
            fontes.append(registrar("CEMADEN", False, str(e)[:500]))
    try:
        rios, chuva_ana = coletar_ana()
        pluv += chuva_ana
        fontes.append(registrar("ANA", True, CACHE_ANA.get("resumo", "")))
    except Exception as e:
        fontes.append(registrar("ANA", False, str(e)[:160]))
    try:
        p2, r2 = coletar_spaguas()
        vistos = {(round(p["lat"] or 0, 3), round(p["lon"] or 0, 3)) for p in pluv}
        pluv += [p for p in p2 if (round(p["lat"] or 0, 3), round(p["lon"] or 0, 3)) not in vistos]
        rios += r2
        fontes.append(registrar("SP Águas", True, f"{len(p2)} pluviômetros, {len(r2)} réguas de rio"))
    except Exception as e:
        fontes.append(registrar("SP Águas", False, str(e)[:300]))
    try:
        avisos = coletar_inmet()
        fontes.append(registrar("INMET", True, f"{len(avisos)} avisos para a cidade"))
    except Exception as e:
        fontes.append(registrar("INMET", False, str(e)[:160]))
    try:
        al = coletar_alertas_cemaden()
        avisos = al + avisos
        fontes.append(registrar("CEMADEN alertas", True, f"{len(al)} alertas ativos para a cidade"))
    except Exception as e:
        fontes.append(registrar("CEMADEN alertas", False, str(e)[:300]))
    try:
        prev = coletar_previsao()
        fontes.append(registrar("Open-Meteo", True, "previsão 72 h"))
    except Exception as e:
        fontes.append(registrar("Open-Meteo", False, str(e)[:160]))
    try:
        atualizar_historico()
        fontes.append(registrar("Histórico", True, "chuva mensal desde " + CFG.get("historico_desde", "2015-01-01")[:4]))
    except Exception as e:
        fontes.append(registrar("Histórico", False, str(e)[:200]))
    try:
        gravar_historico(pluv, rios)
    except OSError:
        pass
    dados = {
        "exemplo": False, "atualizado": agora_iso(), "cidade": CFG["cidade"], "centro": CFG["centro"],
        "limites_chuva": CFG["limites_chuva_mm"], "fontes": fontes,
        "pluviometros": pluv, "rios": rios, "avisos": avisos, "previsao": prev,
    }
    aplicar_limites(dados)
    with ESTADO["trava"]:
        ESTADO["dados"] = dados
    try:
        verificar_alertas(dados)
    except Exception as e:
        print("erro nos alertas:", e, flush=True)
    print(time.strftime("%H:%M"), " | ".join(f"{f['nome']}: {'ok' if f['ok'] else 'FALHOU'} {f['msg']}" for f in fontes), flush=True)


def carregar_historico_rios():
    """Recupera as últimas 48 h de nível do historico_rios.csv ao ligar o servidor."""
    caminho = os.path.join(PASTA, "historico_rios.csv")
    if not os.path.exists(caminho):
        return
    corte = (datetime.now(BRT) - timedelta(hours=48)).isoformat()
    with open(caminho, encoding="utf-8") as f:
        for l in csv.DictReader(f):
            cod, v = l.get("codigo") or "", num(l.get("nivel_cm"))
            if cod.startswith("SIBH-") and v is not None and (l.get("coletado") or "") >= corte:
                SERIE_RIOS.setdefault(cod, []).append([l["coletado"][:16], v])


# ---------------------------------------------------------------- limites e alertas no WhatsApp
NIVEIS = {0: "normal", 1: "nível alto", 2: "transbordou"}
ULTIMO_NIVEL = {}  # item -> nível já avisado


def salvar_config():
    with open(os.path.join(PASTA, "config.json"), "w", encoding="utf-8") as f:
        json.dump(CFG, f, ensure_ascii=False, indent=2)


def limite_rio(codigo):
    tab = CFG.get("limites_rio_cm", {})
    pref = codigo.split("-", 1)[1] if codigo.startswith(("SIBH-", "SPA-")) else codigo
    return tab.get(pref) or tab.get(codigo) or tab.get("padrao")


def nivel_rio(r):
    l, v = r.get("limites") or {}, r.get("nivel_cm")
    if v is None or not l:
        return -1
    transb = l.get("transbordo")
    alto = l.get("alto", l.get("atencao"))
    if transb is not None and v >= transb:
        return 2
    if alto is not None and v >= alto:
        return 1
    return 0


def nivel_chuva(p):
    n = 0
    for k, l in CFG.get("limites_chuva_mm", {}).items():
        v = p.get(k)
        if v is None or not isinstance(l, dict):
            continue
        if v >= l.get("alerta", 1e9):
            n = 2
        elif v >= l.get("atencao", 1e9):
            n = max(n, 1)
    return n


def aplicar_limites(dados):
    for r in dados.get("rios", []):
        r["limites"] = limite_rio(r["codigo"])
    dados["limites_chuva"] = CFG.get("limites_chuva_mm")


def enviar_whatsapp(texto):
    w = CFG.get("whatsapp") or {}
    if not (w.get("telefone") and w.get("apikey")):
        raise ValueError("telefone ou chave do WhatsApp não configurados")
    url = "https://api.callmebot.com/whatsapp.php?" + urllib.parse.urlencode(
        {"phone": w["telefone"], "text": texto, "apikey": w["apikey"]})
    resp = baixar(url, timeout=30, tentativas=1)
    if "error" in resp.lower() and "queued" not in resp.lower():
        raise ValueError(re.sub(r"<[^>]+>", " ", resp).strip()[:200])
    return True


def verificar_alertas(dados):
    w = CFG.get("whatsapp") or {}
    msgs = []
    for r in dados.get("rios", []):
        n = nivel_rio(r)
        if n < 0:
            continue
        antes = ULTIMO_NIVEL.get(r["codigo"], 0)
        if n > antes:
            emoji = "🔴" if n == 2 else "🟡"
            msgs.append(f"{emoji} {r['nome']}: {NIVEIS[n].upper()} — {r['nivel_cm'] / 100:.2f} m")
        elif n < antes and n == 0:
            msgs.append(f"🟢 {r['nome']}: voltou ao normal — {r['nivel_cm'] / 100:.2f} m")
        ULTIMO_NIVEL[r["codigo"]] = n
    for p in dados.get("pluviometros", []):
        n = nivel_chuva(p)
        antes = ULTIMO_NIVEL.get(p["id"], 0)
        if n > antes:
            emoji = "🔴" if n == 2 else "🟡"
            rot = "ALERTA" if n == 2 else "ATENÇÃO"
            msgs.append(f"{emoji} Chuva {rot} em {p['nome']}: {p.get('mm1h') or 0:.1f} mm/1h, {p.get('mm24h') or 0:.1f} mm/24h")
        ULTIMO_NIVEL[p["id"]] = n
    for a in dados.get("avisos", []):
        grave = a.get("fonte") == "CEMADEN" or (a.get("severidade", "").lower() in ("perigo", "grande perigo"))
        chave = a.get("id") or "INMET-" + "|".join(str(a.get(k, "")) for k in ("titulo", "severidade", "inicio"))
        if grave and chave not in ULTIMO_NIVEL:
            msgs.append(f"⚠️ {a.get('fonte', '')}: {a.get('titulo', '')}" + (f" ({a['severidade']})" if a.get("severidade") else ""))
        ULTIMO_NIVEL[chave] = 1
    if not msgs or not w.get("ativo"):
        return
    texto = "Monitor de chuvas e rios – " + CFG.get("cidade", "") + "\n" + "\n".join(msgs[:12])
    if w.get("link_painel"):
        texto += "\n" + w["link_painel"]
    try:
        enviar_whatsapp(texto)
        print("WhatsApp enviado:", " | ".join(msgs[:3]), flush=True)
    except Exception as e:
        print("WhatsApp falhou:", e, flush=True)


def ip_local():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return None


def laco():
    try:
        carregar_historico_rios()
    except Exception as e:
        print("histórico não carregado:", e, flush=True)
    while True:
        try:
            coletar()
        except Exception as e:  # nunca deixa o coletor morrer
            print("erro na coleta:", e, flush=True)
        time.sleep(max(2, CFG.get("intervalo_min", 10)) * 60)


# ---------------------------------------------------------------- servidor web
class Painel(SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=WEB, **k)

    def do_GET(self):
        if self.path.split("?")[0].rstrip("/") == "/api/dados":
            with ESTADO["trava"]:
                d = ESTADO["dados"]
            corpo = json.dumps(d or {"carregando": True}, ensure_ascii=False).encode("utf-8")
            self.send_response(200 if d else 503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)
            return
        if self.path.split("?")[0].rstrip("/") == "/api/config":
            w = dict(CFG.get("whatsapp") or {})
            if w.get("apikey"):
                w["apikey"] = "••••" + w["apikey"][-2:]
            return self._json({"local": self._local(), "whatsapp": w,
                               "limites_rio_cm": {k: v for k, v in CFG.get("limites_rio_cm", {}).items() if not k.startswith("_")}})
        super().do_GET()

    def _json(self, obj, status=200):
        corpo = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def _local(self):
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def do_POST(self):
        rota = self.path.split("?")[0].rstrip("/")
        if not self._local():
            return self._json({"erro": "A configuração só pode ser alterada no próprio computador."}, 403)
        try:
            tam = int(self.headers.get("Content-Length") or 0)
            corpo = json.loads(self.rfile.read(min(tam, 100000)) or b"{}")
        except ValueError:
            return self._json({"erro": "dados inválidos"}, 400)
        if rota == "/api/config":
            w = corpo.get("whatsapp") or {}
            atual = CFG.setdefault("whatsapp", {})
            for k in ("telefone", "apikey", "link_painel"):
                if k in w and not str(w[k] or "").startswith("••••"):
                    atual[k] = re.sub(r"[^\d+]", "", str(w[k] or "")) if k == "telefone" else str(w[k] or "").strip()
            if "ativo" in w:
                atual["ativo"] = bool(w["ativo"])
            tab = CFG.setdefault("limites_rio_cm", {})
            for pref, l in (corpo.get("limites_rio_cm") or {}).items():
                alto, transb = num((l or {}).get("alto")), num((l or {}).get("transbordo"))
                if alto is None and transb is None:
                    tab.pop(pref, None)
                else:
                    tab[pref] = {"alto": alto, "transbordo": transb}
            salvar_config()
            with ESTADO["trava"]:
                if ESTADO["dados"]:
                    aplicar_limites(ESTADO["dados"])
            return self._json({"ok": True})
        if rota == "/api/teste-whatsapp":
            try:
                enviar_whatsapp("✅ Teste do Monitor de chuvas e rios – " + CFG.get("cidade", "") + ". Os alertas vão chegar aqui.")
                return self._json({"ok": True})
            except Exception as e:
                return self._json({"erro": str(e)[:200]}, 400)
        return self._json({"erro": "rota desconhecida"}, 404)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    porta = int(os.environ.get("PORTA", CFG.get("porta", 8080)))
    if os.name == "nt":
        # no Windows, permitir reuso deixaria duas cópias do servidor na mesma porta
        ThreadingHTTPServer.allow_reuse_address = False
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", porta), Painel)
    except OSError:
        print(f"A porta {porta} já está em uso: outro servidor do painel ainda está aberto. "
              "Feche-o (Shift+F5 no VS Code ou feche o terminal antigo) e rode de novo.", flush=True)
        raise SystemExit(1)
    print(f"Painel em http://localhost:{porta}  (Ctrl+C para sair)", flush=True)
    ip = ip_local()
    if ip:
        print(f"No celular (no mesmo Wi-Fi): http://{ip}:{porta}", flush=True)
    threading.Thread(target=laco, daemon=True).start()
    srv.serve_forever()
