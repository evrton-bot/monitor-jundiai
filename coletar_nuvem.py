#!/usr/bin/env python3
"""Coleta UMA vez e grava web/dados.json (para rodar no GitHub Actions, sem servidor).
Guarda o histórico do nível dos rios e o último alerta enviado em estado.json.
WhatsApp: use os segredos CALLMEBOT_TELEFONE e CALLMEBOT_APIKEY do repositório."""
import json
import os

import servidor as S

ESTADO_ARQ = os.path.join(S.PASTA, "estado.json")

if os.path.exists(ESTADO_ARQ):
    with open(ESTADO_ARQ, encoding="utf-8") as f:
        est = json.load(f)
    S.SERIE_RIOS.update(est.get("serie_rios", {}))
    S.ULTIMO_NIVEL.update(est.get("ultimo_nivel", {}))

tel, key = os.environ.get("CALLMEBOT_TELEFONE"), os.environ.get("CALLMEBOT_APIKEY")
if tel and key:
    S.CFG["whatsapp"] = {**(S.CFG.get("whatsapp") or {}), "telefone": tel, "apikey": key, "ativo": True,
                         "link_painel": os.environ.get("LINK_PAINEL", "")}

S.coletar()
with S.ESTADO["trava"]:
    dados = S.ESTADO["dados"]

with open(os.path.join(S.WEB, "dados.json"), "w", encoding="utf-8") as f:
    json.dump(dados, f, ensure_ascii=False)
with open(ESTADO_ARQ, "w", encoding="utf-8") as f:
    json.dump({"serie_rios": S.SERIE_RIOS, "ultimo_nivel": S.ULTIMO_NIVEL}, f, ensure_ascii=False)
print("dados.json gravado:", len(dados["pluviometros"]), "pluviômetros,", len(dados["rios"]), "réguas")
