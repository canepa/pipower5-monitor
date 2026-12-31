# PiPower 5 Monitor

Cruscotto web leggero e in **sola lettura**, con storico, per l'UPS [SunFounder PiPower 5](https://www.sunfounder.com/) per Raspberry Pi.

*[Read in English](README.md)*

![Cruscotto con dati simulati](docs/screenshot-it.png)

- **Stato attuale**: batteria, alimentazione, potenza in ingresso e in uscita, autonomia stimata
- **Storico**: grafici di potenza e batteria per giorno, settimana, mese e anno, energia consumata
- **Registro dei blackout**: inizio, durata, batteria ed energia usate, anche se il Raspberry si riavvia nel mezzo. Rileva anche le interruzioni di una frazione di secondo
- **Cali dell'alimentatore**: quando la tensione che fornisce si abbassa senza mancare del tutto
- **Avvisi sul telefono** (facoltativi): corrente assente, corrente tornata, batteria quasi scarica, tramite [ntfy](https://ntfy.sh)
- **Riepilogo mensile**: blackout, tempo totale, il più lungo e cali dell'alimentatore
- **Leggero**: circa 25 MB di RAM, un piccolo file SQLite, nessun pacchetto Python da installare
- **Sicuro da lasciare acceso**: non può cambiare impostazioni né spegnere nulla, e gira senza root
- Funziona da telefono, segue il tema chiaro o scuro, in 10 lingue
- API JSON, pronta per [Homepage](https://gethomepage.dev) e strumenti simili

> Progetto non ufficiale, non affiliato a SunFounder. **Non sostituisce** il servizio `pipower5` di SunFounder, che gestisce lo spegnimento sicuro a batteria scarica: lascialo installato. I due funzionano insieme.

## Requisiti

- Raspberry Pi con PiPower 5 e I2C attivo (`sudo raspi-config nonint do_i2c 0`, poi riavvia)
- Raspberry Pi OS o un altro sistema basato su Debian con systemd e Python 3.9+, **oppure** Docker

Sviluppato e provato su Raspberry Pi 5 con Debian 13. Altri modelli di UPS non sono supportati.

## Installazione

### Nativa (consigliata)

```sh
git clone https://github.com/canepa/pipower5-monitor.git
cd pipower5-monitor
sudo ./install.sh
```

Poi apri `http://<indirizzo del Raspberry>:8765/`. Per aggiornare, esegui `git pull` e di nuovo `sudo ./install.sh`: lo storico resta.

Per rimuoverlo, esegui `sudo ./uninstall.sh`. Con `--purge` cancelli anche lo storico e le impostazioni.

### Docker

```sh
mkdir pipower5-monitor && cd pipower5-monitor
curl -fLO https://raw.githubusercontent.com/canepa/pipower5-monitor/main/compose.yaml
echo "I2C_GID=$(stat -c %g /dev/i2c-1)" > .env
echo "TZ=$(timedatectl show -p Timezone --value 2>/dev/null || echo Europe/Rome)" >> .env
docker compose up -d
```

L'immagine pronta funziona su Raspberry Pi OS a 64 bit e a 32 bit (ARMv7). Per aggiornare: `docker compose pull && docker compose up -d`.

Il container non è privilegiato: riceve solo `/dev/i2c-1`, gira con un utente senza permessi e ha il file system in sola lettura. Lo storico sta nel volume `data`.

Quale scegliere? Fanno le stesse cose. La versione nativa è un po' più leggera; Docker è comodo se gestisci già tutto con i container. Non avviarle entrambe sulla stessa porta.

### Provarlo senza la scheda

```sh
python3 -m pipower5_monitor --demo
```

Poi apri `http://localhost:8765/`. I dati sono simulati, e la pagina lo dice.

## Impostazioni

Nativa: modifica `/etc/default/pipower5-monitor`, poi `sudo systemctl restart pipower5-monitor`. Docker: aggiungile sotto `environment` in `compose.yaml`.

| Variabile | Predefinito | Significato |
|---|---|---|
| `PM_PORT` | `8765` | Porta |
| `PM_HOST` | `0.0.0.0` | Indirizzo di ascolto. `127.0.0.1` = solo questo computer |
| `PM_INTERVAL` | `5` | Secondi tra due letture complete (1-60) |
| `PM_WATCH_INTERVAL` | `0.1` | Secondi tra i controlli rapidi che rilevano gli eventi brevi. `0` = disattivati |
| `PM_DIP_PERCENT` | `5` | Abbassamento percentuale della tensione in ingresso registrato come calo (1-50) |
| `PM_RETENTION_DAYS` | `0` | Cancella lo storico più vecchio di questi giorni. `0` = conserva tutto |
| `PM_BATTERY_WH` | `14.8` | Energia della batteria, per stimare l'autonomia |
| `PM_NTFY_URL` | vuoto | Indirizzo dell'argomento ntfy per gli avvisi. Vuoto = disattivati |
| `PM_NTFY_TOKEN` | vuoto | Token di accesso ntfy, solo se il tuo argomento lo richiede |
| `PM_ALERTS` | `lost,back,low` | Quali avvisi inviare: corrente assente, corrente tornata, batteria quasi scarica |
| `PM_ALERT_LANGUAGE` | `en` | Lingua degli avvisi, per esempio `it` |
| `PM_I2C_BUS` | `1` | Numero del bus I2C |
| `PM_DB` | impostato dall'installazione | File del database |

Con Docker cambia la porta in `ports`, non con `PM_PORT`.

## Avvisi sul telefono

1. Installa l'app gratuita [ntfy](https://ntfy.sh) sul telefono e iscriviti a un argomento con un nome lungo e difficile da indovinare. Chi conosce il nome può leggere gli avvisi e inviarne di falsi: trattalo come una password.
2. Imposta `PM_NTFY_URL=https://ntfy.sh/<il tuo argomento>` e `PM_ALERT_LANGUAGE=it`, poi riavvia. Funziona anche con un tuo server ntfy.
3. Invia una prova:

```sh
# Nativa
sudo sh -c 'set -a; . /etc/default/pipower5-monitor; cd /opt/pipower5-monitor; python3 -B -m pipower5_monitor --test-alert'
# Docker
docker exec pipower5-monitor python3 -m pipower5_monitor --test-alert
```

L'avviso arriva quando la corrente manca da 10 secondi, quando torna e quando alla batteria restano 10 punti prima dello spegnimento automatico. Le interruzioni più brevi vengono solo registrate. Il testo contiene l'ora o la durata e il livello della batteria, nient'altro.

Durante un blackout l'avviso parte solo se il router e Internet funzionano ancora. Altrimenti il programma continua a riprovare per 24 ore e, quando la connessione torna, ricevi solo l'ultima notizia. Se il router non ha un UPS, è l'avviso di corrente tornata, con l'ora e la durata del blackout; puoi impostare `PM_ALERTS=back,low`.

## Lingue

La pagina segue la lingua del browser: italiano, inglese, tedesco, francese, spagnolo, portoghese, olandese, polacco, giapponese e cinese semplificato. Per tutte le altre usa l'inglese. Per usarne un'altra, sceglila dal menu in alto a destra: la scelta resta memorizzata in quel browser. Per un link in una lingua fissa, aggiungila all'indirizzo: `http://<indirizzo>:8765/?lang=de`.

Correzioni e nuove lingue sono benvenute: sono tutte in [`i18n.js`](pipower5_monitor/static/i18n.js).

Per il widget di Homepage, l'API, il funzionamento interno e la soluzione dei problemi vedi il [README in inglese](README.md#homepage-widget).

## Che cosa può rilevare

La scheda sta dopo l'alimentatore e vede solo ciò che lo attraversa. Le interruzioni di rete brevissime, assorbite dall'alimentatore, non compaiono; tensione, frequenza e disturbi della rete non vengono misurati. Le interruzioni sotto 0,2 secondi circa possono sfuggire. Cali frequenti fanno pensare a un alimentatore o a un cavo inadeguato.

## Sicurezza

Nessun dato viene inviato all'esterno se non attivi gli avvisi sul telefono. La pagina non ha password. Chi raggiunge la porta vede i dati dell'UPS ma non può modificare nulla. Non esporla direttamente su Internet: usa un reverse proxy con autenticazione, o una VPN.

## Licenza

[MIT](LICENSE).
