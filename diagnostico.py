#!/usr/bin/env python3
"""Testa cada fonte e grava as respostas brutas na pasta diagnostico/.
Rodar:  python diagnostico.py   (depois mande o print do terminal)"""
import json
import os
import re

import servidor as S

PASTA = os.path.join(S.PASTA, "diagnostico")
os.makedirs(PASTA, exist_ok=True)


def salvar(nome, texto):
    with open(os.path.join(PASTA, nome), "w", encoding="utf-8") as f:
        f.write(texto)


print("== CEMADEN")
for i, modelo in enumerate(S.CEMADEN_URLS):
    url = modelo.format(uf=S.CFG["uf"])
    try:
        t = S.baixar(url, timeout=40, referer=S.CEMADEN_REFERER)
        salvar(f"cemaden_{i}.txt", t)
        try:
            d = json.loads(t)
            linhas = d if isinstance(d, list) else []
            jund = [l for l in linhas if "JUNDIA" in S.normalizar(l.get("cidade"))]
            print(f"  OK  {url}\n      {len(linhas)} estações em SP, {len(jund)} em Jundiaí; campos: {list(linhas[0].keys())[:14] if linhas else '-'}")
        except ValueError:
            print(f"  ??  {url} respondeu, mas não é JSON (início: {t[:80]!r})")
    except Exception as e:
        print(f"  ERRO {url}\n      {e}")

print("== CEMADEN alertas (painelalertas)")
try:
    t = S.baixar("https://painelalertas.cemaden.gov.br/wsAlertas2", timeout=40)
    salvar("cemaden_alertas.json", t)
    d = json.loads(t)
    sp = [a for a in d.get("alertas", []) if a.get("uf") == "SP"]
    print(f"  OK  {len(d.get('alertas', []))} alertas no Brasil, {len(sp)} em SP; atualizado {d.get('atualizado')}")
    for a in sp[:10]:
        print(f"      {a.get('municipio')}: {a.get('evento')} ({a.get('ult_atualizacao')})")
except Exception as e:
    print(f"  ERRO {e}")

print("== ANA")
consultas = {
    "inventario_municipio": S.ANA + "/HidroInventario?codEstDE=&codEstATE=&tpEst=&nmEst=&nmRio=&codSubBacia=&codBacia=&nmMunicipio=JUNDIA%C3%8D&nmEstado=S%C3%83O+PAULO&sgResp=&sgOper=&telemetrica=1",
    "inventario_rio": S.ANA + "/HidroInventario?codEstDE=&codEstATE=&tpEst=&nmEst=&nmRio=RIO+JUNDIA%C3%8D&codSubBacia=&codBacia=&nmMunicipio=&nmEstado=S%C3%83O+PAULO&sgResp=&sgOper=&telemetrica=1",
    "lista_telemetricas": S.ANA + "/ListaEstacoesTelemetricas?statusEstacoes=0&origem=0",
}
for nome, url in consultas.items():
    try:
        t = S.baixar(url, timeout=120)
        salvar(f"ana_{nome}.xml", t)
        blocos = S.blocos_xml(t, "Table")
        perto = S._estacoes_do_xml(t)
        tags = re.findall(r"<([A-Za-z_][\w\-]*)>", blocos[0])[:20] if blocos else []
        erro = re.search(r"<Error>([^<]*)", t)
        print(f"  OK  {nome}: {len(blocos)} estações no retorno, {len(perto)} perto de Jundiaí"
              + (f" | erro ANA: {erro.group(1)[:100]}" if erro else ""))
        if tags:
            print(f"      campos: {tags}")
        for e in perto[:12]:
            print(f"      {e['codigo']}  {e['nome']}  ({e['rio']})")
    except Exception as e:
        print(f"  ERRO {nome}: {e}")

print("== SP Águas (SIBH)")
for tipo, nome in ((2, "chuva 24 h"), (1, "nível de rio")):
    try:
        itens = S._sibh(tipo, 24 if tipo == 2 else 1)
        salvar(f"spaguas_tipo{tipo}.json", json.dumps(itens, ensure_ascii=False, indent=1))
        print(f"  OK  {nome}: {len(itens)} estações perto de Jundiaí")
        if itens:
            print(f"      campos: {list(itens[0].keys())[:18]}")
        for it in itens[:25]:
            print(f"      {it.get('prefix')}  {S._nome(it)}  [{S._dono(it)}]  value={it.get('value')} read_value={it.get('read_value')} "
                  f"qtd={it.get('qtd')} min={it.get('min_value')} max={it.get('max_value')} param={it.get('param_type')}")
    except Exception as e:
        print(f"  ERRO {nome}: {e}")

print(f"\nRespostas gravadas em {PASTA}")
