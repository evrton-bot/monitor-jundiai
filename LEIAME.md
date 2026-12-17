# Monitor de chuvas e rios de Jundiaí

Painel em tempo real com pluviômetros do CEMADEN, nível dos rios (ANA Telemetria),
avisos do INMET e previsão de chuva (Open-Meteo). Tudo com dados abertos, sem cadastro.

## Como rodar no VS Code

1. Instale o **Python 3.9 ou mais novo** (python.org). No Windows, marque "Add Python to PATH".
2. No VS Code: **Arquivo > Abrir Pasta…** e escolha a pasta `monitor-jundiai`.
3. Aceite instalar a extensão Python, se o VS Code sugerir.
4. Aperte **F5** (ou abra o Terminal e rode `python servidor.py`).
5. Abra no navegador: **http://localhost:8080**

Não precisa instalar nenhuma biblioteca: só a biblioteca padrão do Python.
A primeira coleta leva até 1 a 2 minutos (a lista de estações da ANA é grande).
No terminal aparece, a cada coleta, quais fontes funcionaram.

## Abrir no celular

**Em casa (mesmo Wi-Fi):** ao ligar, o terminal mostra uma linha
`No celular (no mesmo Wi-Fi): http://192.168.x.x:8080`. Digite esse endereço no
navegador do celular. Na primeira vez, o Windows pode perguntar sobre o Firewall:
marque **Redes privadas** e clique em **Permitir**.

**Fora de casa (4G):** instale o `cloudflared` (gratuito, da Cloudflare) e rode
num segundo terminal: `cloudflared tunnel --url http://localhost:8080`.
Ele mostra um endereço `https://...trycloudflare.com` que abre de qualquer lugar.
O endereço muda cada vez que você liga. O computador precisa ficar ligado.

## Alertas no WhatsApp

Abra o painel **no próprio computador** e role até **Configurar alertas**:

1. Salve no celular o contato do CallMeBot (serviço gratuito). O número muda às vezes: veja em callmebot.com (em dez/2026: **+34 694 29 84 96**).
2. Mande para ele: `I allow callmebot to send me messages`.
3. Ele responde com a sua **apikey**. Cole no painel junto com o seu número
   (+55 DDD número), marque "Enviar alertas automáticos" e clique **Salvar**.
4. Clique **Enviar mensagem de teste**.

Você recebe mensagem quando: um rio passa do **nível alto** (amarelo) ou
**transborda** (vermelho), volta ao normal, ou a chuva passa dos limites de
atenção/alerta. Só avisa quando a situação muda, para não repetir.

## Cotas dos rios

Na mesma tela, para cada régua, preencha em metros:
- **Nível alto (amarelo):** rio cheio, mas ainda dentro da calha.
- **Transbordo (vermelho):** a altura em que a água sai da calha.

Os valores oficiais devem vir da Defesa Civil.

## Se alguma fonte falhar

Rode `python diagnostico.py` no terminal do VS Code. Ele testa cada endereço,
mostra quantas estações achou e grava as respostas na pasta `diagnostico/`.
Mande o print do terminal para ajustarmos.

## Arquivos

| Arquivo | Para que serve |
| --- | --- |
| `servidor.py` | Busca os dados a cada 10 minutos e entrega o painel |
| `diagnostico.py` | Testa CEMADEN e ANA e mostra o que cada um devolve |
| `config.json` | Cidades, raio de busca, limites de alerta de chuva e de rio |
| `web/index.html` | O painel (mapa, gráficos, tabela) |
| `historico_chuva.csv`, `historico_rios.csv` | Criados sozinhos; guardam cada coleta |

## Ajustes importantes

- **Cotas de alerta dos rios**: em `config.json`, `limites_rio_cm`, coloque por código
  de estação as cotas oficiais da Defesa Civil (em centímetros).
- **Estações fixas da ANA**: se a busca automática não achar uma régua, coloque em
  `ana_estacoes_fixas`, por exemplo
  `{"codigo": "62xxxxxx", "nome": "Rio Jundiaí - ...", "rio": "Rio Jundiaí", "lat": -23.19, "lon": -46.89}`.
- **Limites de chuva**: `limites_chuva_mm` (1 h, 24 h, 72 h).

## Fontes

- CEMADEN: `resources.cemaden.gov.br/graficos/interativo/getJson2.php?uf=SP` (o mesmo dado do Mapa Interativo).
  Não é API oficial; se mudar, a alternativa é a PED com cadastro. Cite: "Dados da rede observacional CEMADEN/MCTI".
- ANA: `telemetriaws1.ana.gov.br/ServiceANA.asmx` (ListaEstacoesTelemetricas e DadosHidrometeorologicos).
- INMET: `apiprevmet3.inmet.gov.br/avisos/ativos`.
- Open-Meteo: `api.open-meteo.com` (uso não comercial gratuito).

Sem o servidor (abrindo só o `index.html`), o painel mostra **dados de exemplo**.

## Próximos passos

- Postos do SP Águas (SIBH) e estação hidrológica do CEMADEN na Vila Graff.
- Alertas por Telegram/WhatsApp/e-mail quando passar dos limites.
- Hospedar num servidor para abrir no celular de qualquer lugar.
