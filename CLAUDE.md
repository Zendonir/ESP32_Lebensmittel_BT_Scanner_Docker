# Projektdokumentation für Claude

Lebensmittel-Inventarsystem, Version 2. Nachfolger von
`ESP32_Lebensmittel_BT_Scanner`, komplett neu aufgebaut.

**Die eine Regel, aus der sich alles andere ergibt:** der Docker-Container hält
Daten und Ablauf, der ESP32 ist ein Terminal. Kommt eine neue Funktion dazu,
gehört sie zuerst in den Server. Die Firmware wird nur angefasst, wenn neue
*Hardware* angesprochen werden muss.

---

## Aufbau

```
server/app/
  main.py        FastAPI, Web-Auslieferung, optionaler Passwortschutz
  config.py      Einstellungen aus der Umgebung (kein Config-File!)
  models.py      ORM: inventory, events, products, templates, categories,
                 locations, devices, print_jobs, settings
  api/           inventory · catalog · labels · brother · system · firmware · haushalte ·
                 sprache · freitext
  device/        protocol · hub · workflow · routes
  services/      inventory · labels · calibration · categories · openfoodfacts ·
                 notify · scheduler · dates · mengen · settings_store · seed · importer ·
                 firmware · updates · deploy · zeichen · hochformat · haushalte ·
                 druckertest · mhd_ocr (MHD vom Foto, lokal) · sprache (Assist) · freitext ·
                 brother (TD-2020A am WLAN-Printserver) · brother_layouts
  fonts/         DejaVu Sans fuer das Hochformat-Bild (im Repo, damit Test und
                 Container gleich umbrechen)
server/web/      index.html · mobile.html · freitext.html · js/ · css/ (kein Build-Schritt)
                 js/vendor/  ZXing – Barcodes aus der Handykamera, siehe
                             das README dort
firmware/scripts/ gen_gfx_font.py  · preview_screens.py (Bildschirme ansehen,
                  ohne zu flashen – Zweitschrift von Screen.cpp!)
firmware/src/    main.cpp · core/ · scanner/ · ui/ · printer/ · usb/
```

## Server

```bash
python3 -m venv .venv && .venv/bin/pip install -r server/requirements-dev.txt
cd server && DEVICE_TOKEN=dev ../.venv/bin/uvicorn app.main:app --reload
cd server && ../.venv/bin/python -m pytest tests -q
../.venv/bin/ruff check server/app server/tests
```

### Regeln

* **Bestandsänderungen laufen ausschließlich über `services/inventory.py`.**
  Nie direkt `session.add(InventoryItem(...))` in einer Route – sonst fehlen
  Etikettennummer, Event-Log oder Druckauftrag. Genau diese Duplizierung war im
  ersten Projekt (`App::finishStorageWorkflow()` vs. HTTP-Route) eine stete
  Fehlerquelle.
* **Datumsangaben sind intern immer ISO** (`YYYY-MM-DD`). Umgewandelt wird nur
  in `services/dates.py`; die Schemas rufen das über einen Validator auf.
* **`inventory` ist Zustand, `events` ist Protokoll.** Der Bestand wird nie aus
  Events rekonstruiert.
* Nach einer schreibenden Operation `hub.notify_ui("<bereich>")` aufrufen, damit
  offene Browser sich aktualisieren.
* Sicherheitsrelevantes (Token, Passwort, Datenbank) kommt aus der Umgebung;
  nur Bedienbares (Helligkeit, Papierbreite) gehört in `settings_store`.
* **Haushalte:** Die Web-Seite eines Haushalts liegt unter `/h/<id>/` und
  schickt `X-Haushalt` mit (`api.js`). Neue Listen/Zahlen filtern über
  `haushalte.aus_anfrage()` – ohne Kopf (Verwaltung, `/?alle=1`) gilt alles.
  Terminals tragen ihren Haushalt in `Device.household` / `DeviceSession.household`.
  Entnimmt ein Haushalt bei einem anderen, steht das beim Besitzer im Event
  (`household` = Besitzer, `payload.fremd` = Entnehmer).
* Neue Einstellungsschlüssel brauchen einen Eintrag in
  `settings_store.DEFAULTS` – `PATCH /api/settings/{key}` lehnt Unbekanntes ab.

### Geräte-Workflow

`device/workflow.py` ist der Nachfolger von `App.cpp`. Ein Bildschirm besteht
aus Name (Konstante oben in der Datei), einer `_screen_*`-Funktion und einer
`_tap_*`-Funktion; `render()` und `on_tap()` verteilen darauf.

Der Zustand (`DeviceSession`) liegt im Arbeitsspeicher und wird beim Trennen
verworfen – nach einem Reconnect steht das Gerät auf dem Startbildschirm.

Die Firmware kennt diese Darstellungsarten: `tiles`, `list`, `date`, `number`,
`message`, `keyboard`, `home`, `cards`, `datepad` – `number` mit `meta.pad`
als Ziffernblock (ältere Firmware zeigt dann +/−). Wer eine weitere braucht,
muss die Firmware anfassen – vorher prüfen, ob sich das Ziel mit den
vorhandenen erreichen lässt.

## Firmware

```bash
cd firmware && pio run                 # bauen
cd firmware && pio run --target upload # flashen
```

### Regeln

* **Keine Fachlogik.** Kein Etikettenlayout, keine Produktabfrage, keine
  Bestandsentscheidung. Kommt die Versuchung auf, gehört die Sache in den
  Server.
* **Ein Loop, keine eigenen Tasks.** Version 1 hatte vier davon, jeder mit
  Schutzflags, die bei einem fehlgeschlagenen `xTaskCreate` hängenblieben.
* **Nichts blockieren.** Kein `delay()` außer den 5 ms am Loop-Ende, keine
  synchronen HTTP-Aufrufe. Druckaufträge gehen Block für Block hinaus, und
  nur so viel, wie gerade in den Sendepuffer passt (`Printer::process`) – ein
  Hochformat-Etikett braucht bei 9600 Baud rund zehn Sekunden.
* `esp_task_wdt_reset()` steht als **erste** Zeile im Loop – danach darf jeder
  Zweig früh zurückkehren.
* **Task-Stacks niemals in PSRAM.** PSRAM hängt am selben Cache-Controller wie
  der Flash; bei abgeschaltetem Cache (NVS-Schreibvorgang) löst das
  `assert esp_task_stack_is_sane_cache_disabled()` aus.
* `-DUSE_HSPI_PORT=1` ist Pflicht, keine Optimierung. Ohne das dereferenziert
  TFT_eSPI auf dem ESP32-S3 eine ungültige SPI-Registerbasis → Panic mit
  `EXCVADDR=0x10`.
* Die BLE-Kopplung ist eine Zustandsmaschine (`BLEScanner::State`) und muss
  es bleiben: **kein blockierender Aufruf im Loop.** `getResults()` und ein
  synchrones `connect()` haben das Gerät sekundenlang stillstehen lassen –
  inklusive Touch. Es gibt für beides eine asynchrone Variante.
* Der Zustand wird auf **jedem** Ausstiegspfad zurückgesetzt, nicht nur in
  `onDisconnect` – sonst bleibt der Scanner für immer im Zustand „verbinde…".
* Ein bekannter Scanner wird **nicht gesucht**, sondern über einen gerichteten
  Verbindungswunsch ohne Zeitgrenze erwartet (`AutoConnect`). Den hält der
  Controller offen; die Verbindung steht in dem Moment, in dem der Scanner
  eingeschaltet wird. Suchläufe kosten Funkzeit, die neben WLAN im selben Band
  fehlt.
* Aufgebaut wird **schnell** (15–30 ms, Latenz 0), und die Verschlüsselung
  startet schon in `onConnect` (`secureConnection(true)`). Erst nach dem
  Abonnieren wird auf sparsam (30–50 ms, Latenz 4) umgestellt. Mit den
  sparsamen Werten von Anfang an durfte der Scanner sich je GATT-Abfrage bis
  zu 250 ms Zeit lassen – das waren Sekunden bis „bereit“.
* Wie lange der Scanner nach dem letzten Barcode verbunden bleibt, kommt vom
  Server (`device_ui.scanner_minutes` in der config-Nachricht, 0 = nie
  trennen); `BLE_IDLE_TIMEOUT_MS` ist nur der Startwert.
* Es bleibt immer **genau eine** Kopplung gespeichert. Sonst zeigt
  `getBondedAddress(0)` nach einem Scannerwechsel womöglich auf das alte Gerät.
* Töne laufen über den **ES8311-Codec**, nicht über einen Piezo – das Board
  hat keinen. Dazu gehören die Spannungsschienen des AXP2101, die I2S-Takte
  und die Endstufe am Expander (EXIO7). Auf der 3.5B läge MCLK auf GPIO44 –
  das ist dort der Drucker. Der Codec taktet sich deshalb aus BCLK
  (`I2S_MCLK -1`, Register 0x01/0x02 in `Audio.cpp`); GPIO44 nie als MCLK
  ausgeben.
* Umlaute auf dem Drucker gehen über `toCp1252()`; der Drucker kennt kein UTF-8.

## Bekannte Fallstricke

| Problem | Lösung |
|---|---|
| SPI-Panic `EXCVADDR=0x10` | `-DUSE_HSPI_PORT=1` |
| Scanner koppelt nicht mehr | Zustand auf jedem Ausstiegspfad zurücksetzen, Abbruch in `loop()` |
| Gerät friert ein, Touch tot | Blockierender Aufruf im Loop (BLE-Suche, TCP-Aufbau, `uart.flush()`) |
| Kryptische Zeichen auf dem Etikett | `toCp1252()` benutzen |
| Doppelte Etikettennummern | nur `services/labels.next_labels()` verwenden (Lock!) |
| MHD wird falsch angezeigt | ISO speichern, `to_display()` erst beim Ausgeben |
| Änderung erscheint nicht im Browser | `hub.notify_ui(...)` vergessen |
| JSON-Liste in der Datenbank ändert sich nicht | neue Liste zuweisen, nicht `append()` – SQLAlchemy erkennt In-Place-Änderungen nicht |
| Druckauftrag verschwindet | nie direkt senden, immer über `print_jobs` |
| Terminal zeigt „Kein Server" | Token in `.env` und im WLAN-Portal vergleichen |
| Etikett läuft auf das nächste über | Totbereich in den Einstellungen eintragen; der Druckkopf erreicht den Anfang nicht |
| Etikett soll um 90° gedreht (hochkant) gedruckt werden | Layout `hochformat`: der Server zeichnet ein Bild (`services/hochformat.py`), dreht es und schickt es als gepackte Rasterstreifen. `ESC V` dreht nur Zeichen, die Zeile nicht – und `rotate` stand nie in der Druckauftrag-Nachricht, der alte Schalter "Text drehen" wirkte also gar nicht |
| Hochformat druckt leer oder verzerrt | Bildmodus (`printer.raster_mode`) aus dem Messstreifen, Punkt 2: das der drei Quadrate A/B/C, das maßhaltig ist. Leere Etiketten mit Meldung "Firmware kann kein Hochformat": Terminal meldet `raster2` nicht in `caps` |
| Druckaufträge stehen nach einem Reconnect ewig auf `queued`, Versuche 0 | Die alte Verbindung wird oft erst *nach* dem hello der neuen abgebaut. Aufräumen nur, wenn `hub.unregister()` True liefert, und `drop_session(id, sess)` nur mit der eigenen Sitzung – sonst verschwinden die Fähigkeiten der neuen und das Gerät gilt als offline |
| Hochformat-Auftrag wird nach Firmware-Update verworfen | Fähigkeiten gelten je Verbindung (`DeviceSession.caps` aus hello), nicht aus der Datenbank – vor dem hello bleiben solche Aufträge liegen, statt an veralteten Angaben zu scheitern |
| Rasterblock druckt Müll oder gar nicht | Beim Rasterblock ist `h` die Zeilenzahl der Daten – `render_label` darf sie nicht überschreiben. Bei `ESC * 33` ein Vielfaches von 24, sonst wird das letzte Band zu lang |
| Große Nachricht kommt nie an | WebSockets nimmt höchstens 15 KB, die Firmware 14 KB (`MAX_MESSAGE_BYTES`). Bilddaten deshalb PackBits-gepackt (`z: "rle"`) |
| Drucker langsam, Baudrate hochsetzen | `printer.baud` (Etiketten → Einrichten, Schritt 3) muss zur Einstellung **des Druckers** passen, sonst Zeichensalat. Sie reist mit jedem Auftrag (`"baud"` im print), die Firmware stellt vor dem Auftrag um, erst wenn die Leitung leer ist (`uart_wait_tx_done` mit 0 Ticks). Nicht 9600 geht nur an Terminals mit `baud` in `caps` |
| Rückzug wirkt nicht, obwohl der Drucker es kann | Befehl prüfen: viele namenlose Drucker kennen statt `ESC j` nur `ESC K` (`printer.backfeed_cmd`). ESC K geht als `raw`-Block mit `h` = −Punkte hinaus und braucht die Fähigkeit `raw` |
| `write()` blockiert trotz Prüfung | `availableForWrite()` meldet bei *vollem* Sendepuffer den Platz im 128-Byte-FIFO statt 0. Deshalb immer mindestens `MIN_FREE` (256) verlangen |
| Folgeetiketten wandern | Ein Etikett muss **genau** eine Teilung Papier verbrauchen, siehe `total_dots()`. Damit das keine Hoffnung bleibt, traegt jeder Block seine Hoehe in `h`, und die Firmware setzt `ESC 3` ausdruecklich darauf - `ESC @` stellt sonst den Standardabstand des Druckers ein (~34 statt 24 Punkte) |
| QR-Code wird nicht gelesen | Module muessen quadratisch sein und eine Ruhezone haben; die Reservierung ist ein Vielfaches von 8, weil `ESC *` in Baendern druckt |
| Einstellung wirkt nicht | Erst pruefen, ob sie ueberhaupt gelesen wird - `post_feed_dots`, `printer.qr` und `printer.code128` standen jahrelang in der Oberflaeche, ohne dass sie jemand auswertete |
| Etikett laeuft trotzdem ueber | `render_label()` meldet es in `overflow`; kleinerer Code oder kuerzerer Zuschnitt |
| Neuer Blocktyp im Druckprotokoll | Lieber ein Merkmal an einem vorhandenen Block als ein neuer Typ - eine aeltere Firmware laesst unbekannte Typen stillschweigend fallen (siehe `feed` mit `form`) |
| Versatz summiert sich ueber die Rolle | Bei gestanzten Etiketten `label_end: "formfeed"` - der Drucker sucht die Luecke mit seinem Sensor (`GS FF`) und registriert bei jedem Etikett neu, statt unserer Rechnung zu vertrauen |
| Welche Fassung laeuft hier? | System-Panel, "Fassung" - aus `APP_VERSION`/`APP_COMMIT`/`APP_BUILT`, gesetzt beim Bau des Abbilds. Version **nirgends** ein zweites Mal eintragen, sonst widersprechen sich die Angaben |
| Update-Knopf meldet Fehler, obwohl es lief | Watchtower beendet genau den Container, der die Anfrage gestellt hat - die Antwort kann nicht ankommen. Ein Abriss gilt in `deploy.trigger()` deshalb als Erfolg |
| Abbild-Tags | `:latest` folgt den **Releases**, nicht jedem Commit - wer den Kopf von main will, nimmt `:main`. Releases legt `release.yml` selbst an, sobald CI auf main gruen ist (Patch-Stufe; groessere Spruenge von Hand ueber *Run workflow*) |
| Release-Tag loest image.yml/firmware-release.yml nicht aus | Absicht von GitHub: ein mit `GITHUB_TOKEN` gesetzter Tag stoesst keine Ablaeufe an. `release.yml` ruft beide deshalb selbst auf (`workflow_call`) und reicht Nummer und Commit als Eingabe durch |
| Terminal bietet fuer immer "Update" an | Die Firmware muss unter demselben Namen laufen, unter dem der Server sie aus dem Release ablegt: `FIRMWARE_VERSION` = Release-Tag, gesetzt im Release-Bau, gelesen von `scripts/version.py` |
| Der Server soll sich selbst aktualisieren | Er laedt und startet **keinen** Code aus dem Netz. `services/deploy.py` schickt nur eine Anfrage an einen Dienst, der den Container ersetzen darf; das Abbild bleibt das, was in der Registry steht |
| GitHub-Vergleich meldet immer "aktuell" | `/compare/base...head` liefert `ahead_by` fuer das, was head voraus ist - `behind_by` ist die Gegenrichtung und bleibt dabei 0 |
| Messstreifen faellt in die Etikettenluecken | Ein Test je Etikett, jedes Stueck auf genau eine Teilung aufgefuellt (`calibration.build(stack_mm=…)`). Die Zeilenstrecke richtet sich nach der Etikettenhoehe, der Sollwert steht im Druck und in `anleitung()` |
| Namenloser Drucker, kein Datenblatt | Nicht raten: `POST /api/labels/calibrate` druckt einen Messstreifen, der Zeilenabstand, Rastergeometrie, Rueckzug und Lueckensensor mit dem Lineal ablesbar macht (`services/calibration.py`) |
| Umlaute tanzen in der Zeile | Hinting staucht Zeichen mit Aufsatz; `gen_gfx_font.py` zieht die Grundlinie nach |
| "Kuhlschrank" statt "Kühlschrank" auf dem Terminal | Umlautpunkte waren in 16 px je ein Pixel. `gen_gfx_font.py` bringt sie auf 2x2 (`_punkte_verstaerken`) - Schriften nach einer Aenderung neu erzeugen |
| Kamera-Scan geht am iPhone nicht | Safari hat kein `BarcodeDetector` (ZXing springt ein) **und** braucht HTTPS |
| Terminal steht nach einem Netzausfall dauerhaft in der Einrichtung | Das selbsttaetig geoeffnete Portal schliesst sich wieder (`Net::stopPortal`); von Hand geoeffnet bleibt es offen |
| Barcode falsch, mit Zeichen davor | `_buffer` wird auf jedem Trennpfad geleert - ein abgebrochener Code klebte sonst vorn am naechsten |
| Scan geht spurlos verloren | Uebergabe an den Hauptloop nur unter dem Mutex, und `_buffer` bleibt stehen, wenn sie misslingt |
| Rueckwaerts unerklaerliche Abstuerze im Heap | Kein `String` ohne Mutex zwischen NimBLE-Task und Hauptloop anfassen |
| Touch tot, Rest laeuft | `Touch::poll()` sucht den Controller alle 2 s erneut - beim Start wie im Betrieb |
| SD-Karte wird nicht erkannt, wenn sie spaeter kommt | `SdStore::ensureMounted()` versucht es weiter, solange keine sitzt |
| Etikett kommt doppelt aus dem Drucker | Ein Auftrag in `sent` wird nur beim Reconnect erneut geschickt, sonst nie |
| Druckauftrag steht ewig auf `sent` | Nach `PRINT_STALE_SECONDS` zurueck in die Schlange |
| Test scheitert mit `Permission denied: '/data'` | `Settings` friert beim **ersten** Import von `app.config` ein. Umgebungsvariablen fuer Tests gehoeren deshalb in `tests/conftest.py` - pytest laedt die vor jedem Testmodul. In einer Testdatei gesetzt gilt es nur, solange die zufaellig die alphabetisch erste ist |
| SQLite-PRAGMA wirkt nicht | `foreign_keys`/`synchronous` gelten je Verbindung - gehoeren in den `connect`-Listener in `db.py`, nicht in `init_db()` |
| Nach einem Update fehlen halbe Masken, ohne Fehlermeldung | Der Browser hat das neue `index.html`, aber noch das alte `app.js`. Einstellungsfelder werden deshalb ueber `fillSettings()` gefuellt, das nur ueber vorhandene `[data-setting]`-Elemente laeuft - ein entferntes Feld darf nie den Rest mitreissen |
| Browser holt die neue Datei trotzdem nicht | `no-cache` wirkt nur auf kuenftige Antworten; wer die alte Datei schon hat, fragt gar nicht erst. Die Kennung steht deshalb im **Pfad** (`/static/v/<kennung>/…`) und nicht als `?v=` - `app.js` importiert `./api.js` relativ, ein Abfrageteil an `app.js` liesse `api.js` alt |
| Firmware-Bau in der Werkstatt bricht mitten drin ab (`Failed to install Python dependencies into penv`) | Kein Fehler am Code. Die Plattform sucht ihren eigenen Kern als `platformio`, installiert ist er als `pioarduino-core` - sie laedt ihn deshalb einmal pro Bauumgebung neu, und einer der Ladevorgaenge faellt um. Gebaut wird darum mit `PLATFORMIO_OFFLINE=1`; ans Netz darf nur `pio pkg install` davor |
| Etikett soll „Rückzug → Länge → Vorschub“ drucken | `printer.label_sequence: "einfach"`: Rückzug, dann der Inhalt auf genau `label_height_mm` aufgefüllt, dann `label_gap_mm` leer. Totbereich wird dabei nicht gerechnet. Standard bleibt `"teilung"` |
| Walze dreht zwischen Etiketten durch, Papier bleibt stehen | Erst die Rechnung prüfen: im Ablauf „einfach“ muss Höhe + Vorschub danach − Rückzug **genau** der Etikettenabstand sein (`labels.ablauf_einfach`), sonst wandert jedes Etikett, bis der Rückzug eine Etikettkante unter die Walze zieht – das rattert. Mit `printer.label_pitch_mm` rechnet sich der Vorschub danach selbst aus. Dreht es dann noch durch: `printer.feed_mode` „leerzeilen“/„bild“ druckt den Vorschub im langsameren Drucktempo, `feed_step_dots` zerlegt ESC J. Summe und Teilung bleiben in jedem Fall gleich; `form`-Vorschübe werden nie umgewandelt |
| Feld mit `hidden` ist trotzdem zu sehen | `label.field { display: flex }` schlug das Attribut. Deshalb steht ganz oben in `app.css` `[hidden] { display: none !important; }` – nicht entfernen |
| Eigenes Etikett zusammenstellen | Aufteilung `eigen`: `printer.label_custom` ist eine Liste `{feld, stil, unterstrichen}` (Felder/Stile in `labels.EIGEN_FELDER`/`EIGEN_STILE`). Leere Werte fallen weg, `_fit()` kuerzt von hinten, MHD und Code bleiben |
| Scanner ist „da“, aber erst Sekunden später benutzbar | Verbindungsparameter beim Aufbau schnell, Verschlüsselung sofort in `onConnect` – siehe Firmware-Regeln. Wie lange die Kopplung gedauert hat, meldet die Telemetrie (`scanner.setup_ms`) |
| Scanner trennt „von selbst“ | Trenngrund steht unter Terminals (`scanner.reason`, lesbar über `services/scanner.py`). 0x13 = der Scanner legt selbst auf – dessen Energiesparen, einstellbar nur am Scanner; 0x16 = das Terminal (Verbindungsdauer) |
| Neuer Einstellungsschlüssel fehlt in bestehenden Installationen | `settings_store.get()`/`all_settings()` füllen gespeicherte Bereiche mit `DEFAULTS` auf (`_mit_vorgaben`). Ohne das zeigte die Oberfläche ein leeres Feld und ans Terminal ging der Wert nie |
| Neue Einstellung in der Oberflaeche | Feld mit `data-setting="bereich.schluessel"` (und `data-art="int"`/`"float"` fuer Zahlen) - es speichert sich beim Aendern selbst. Kein eigener Speichern-Knopf; `test_oberflaeche.py` prueft, dass der Schluessel in `settings_store.DEFAULTS` steht |
| Kategorie/Lagerort umbenannt, Artikel fallen aus dem Filter | Namen stehen an Artikeln als Text. Umbenennen nur ueber `inventory.rename_category()`/`rename_location()`, die Artikel, Vorlagen, Produkte und Terminals nachziehen |
| `?` statt Anfuehrungszeichen oder Strich auf Etikett/Terminal | Beide kennen nur Latin-1. Text zur Hardware laeuft durch `services/zeichen.py` (in `render_label` und `protocol.screen`/`toast`) - neue Wege zur Hardware ebenso |
| Druckereinstellung in der Oberflaeche geaendert, wirkt nicht | Steht sie in `settings_store.FEST`? Baudrate 9600, 32 Zeichen, Aufteilung `eigen`, Ablauf `einfach` ohne Etikettenabstand, ESC K, Bildmodus B gelten fest und schlagen Gespeichertes. Einstellbar sind nur Breite, Etikettenhoehe, Code, Zeilen, Rueckzug, Nachlauf (`label_gap_mm`) und Vorschub als |
| Lagerort verfaellt / Scan fragt nach dem Ort | Gezaehlt wird ab dem letzten **Erfassen** (Einlagern oder Ort waehlen, `DeviceSession.erfasst()`), nicht ab dem letzten Antippen; Dauer `device_ui.location_minutes`. Gefragt wird erst, wenn eingelagert werden soll (`ort_erfragen`, Ton `ort`); der Scan wartet in `sess.pending` und laeuft nach der Wahl weiter |
| Browser zeigt sein eigenes Passwortfenster / Handy fragt bei jedem Start | Anmeldung laeuft ueber `/login` und das Cookie aus `services/anmeldung.py` (HMAC aus UI_PASSWORD + DEVICE_TOKEN, ein Jahr). Die API antwortet mit 401 **ohne** `WWW-Authenticate`, Seiten leiten per 303 auf `/login` um (`require_ui_page`) |
| Etikett druckt beim falschen Haushalt / gar nicht | Ziel bestimmt `workflow.druckziel()`: gewaehltes Terminal, sonst das eine verbundene des Haushalts, sonst fest am ersten Terminal des Haushalts (`PrintJob.device_pk`, druckt beim Reconnect). Mehrere verbundene: `POST /api/labels` antwortet 409 mit Auswahl. `flush_print_queue` holt nur fest zugeordnete und offene Auftraege des eigenen Haushalts (`PrintJob.household`) |
| `/api/health` 401 / Container "unhealthy" | Der Healthcheck kennt kein Passwort - `system.public_router` liegt ohne Anmeldung und sagt dann nur `{"status": "ok"}` |
| Live-Anzeige ueber den Reverse Proxy tot, Log zeigt `GET /ws/ui … 404` | Der Proxy reicht den WebSocket-Upgrade nicht durch (Nginx Proxy Manager: "Websockets Support") |
| MHD-Vorschlag passt nicht zum Lagerort | Rechnet `services/haltbarkeit.vorschlag()`: Lagerart des Orts (`Location.kind`: raum/kuehl/tiefkuehl), dann Produkt (`Product.haltbarkeit`) vor eigenen Tagen (nicht im Gefrierschrank) vor Kategorie (`Category.haltbarkeit`, Vorgabe `STANDARD`). Terminal, Handy und Verwaltung nutzen dieselbe Funktion |
| Eingefrorenes MHD zu kurz / tiefgekühlt Gekauftes wird verlängert | `haltbarkeit.eingefroren()`: im Gefrierschrank wird ein aufgedrucktes MHD auf den Gefrier-Vorschlag angehoben (nie verkürzt), ausser die Ware wird schon gefroren verkauft – dann 1:1. Das entscheidet `Product.lagerart` aus OpenFoodFacts (`openfoodfacts.lagerart()`: `storage_conditions_tags`, dann Kategorie `en:frozen-foods`, dann Packungstext vor „nach dem Öffnen“), ohne Angabe die Kategorie „Tiefkühl“. Greift am Terminal (Datum eintippen), am Handy (`GET /api/haltbarkeit/eingefroren`, gescannt oder eingetippt) und beim Umlagern per PATCH ohne eigenes Datum. Produkte aus der Zeit davor holen beim nächsten Scan **einmal** nur die Lagerart nach (`_lagerart_fehlt`/`_lagerart_nachholen`, Merker `Product.lagerart_abgefragt`; misslingt es, frühestens nach `NACHHOLEN_ABSTAND` = 1 Tag wieder) – Name/Marke/Kategorie bleiben. Kategorie-Tags zählen auch auf Deutsch/Französisch (`_TK_KATEGORIE`). Falsch erkannt: Haken „Im Original gefroren“ ganz oben in der Handy-Maske (Scan-Antwort `product.gefroren`, `LabelCreate.gefroren`, Rechnung mit `?gefroren=`). `haltbarkeit.gefroren_setzen()` schreibt gesetzt immer fest (ausser `lagerart` ist schon `tiefkuehl` – die Kategorie allein reicht nicht, sie kann gerade erst aus der Maske stammen), weggenommen nur, wenn es sonst als gefroren gaelte; dabei `Product.lagerart_fest` – dann kein Rückfall auf die Kategorie und OpenFoodFacts überschreibt nicht. Mit gesetztem Haken bietet die Maske nur Gefrierorte an (`orteFiltern()` in `mobile.html`, Lagerart wie `art_raten`); gibt es keinen, bleiben alle Orte |
| Vorlagen/Stammdaten sichern, umziehen, teilen | Stammdaten → Import / Export (`services/stammdaten.py`, `GET /api/stammdaten/export?teile=`, `POST /api/stammdaten/import?modus=ergaenzen|ueberschreiben&probe=`). Teile: Haushalte, Kategorien, Lagerorte, Vorlagen, Produkt-Cache – kein Bestand (dafür die DB-Sicherung). Zuordnung über den Namen (Vorlage: Name + Kategorie, Produkt: Barcode), gelöscht wird nie; danach höchstens ein Standard-Lagerort. Neues Feld an einem dieser Modelle → in `stammdaten.FELDER` eintragen, sonst fehlt es im Export. Die Haltbarkeit der Kategorie ist nur Grundempfehlung: neue Vorlagen bekommen sie vorausgefüllt als eigene Werte (Verwaltung und Handy), bestehende mit 0 fallen weiter auf die Kategorie zurück |
| KI-Vorschlag kommt nicht | `services/ki.py` braucht `ANTHROPIC_API_KEY` in der Umgebung und `ki.aktiv`. Terminal fragt im Hintergrund (`ki.im_hintergrund`) und merkt es am Produkt – wirkt ab dem naechsten Scan; das Handy fragt direkt (`POST /api/ki/vorschlag`) |
| Terminal "haengt" ohne Server | Jeder vergebliche TCP-Aufbau blockiert bis `WEBSOCKETS_TCP_TIMEOUT`. Deshalb: Abstand waechst 5/10/20 s (`WS_RECONNECT_MAX_MS`), und waehrend der Bedienung (`Net::noteUserActivity`, `USER_QUIET_MS`) wird ohne Verbindung gar nicht verbunden. Das selbsttaetig geoeffnete Portal laeuft nebenher und legt Scanner/Touch nicht mehr still |
| Offline-Betrieb | Ohne Server sammelt `OfflineQueue` (NVS, 40 Eintraege, uebersteht Neustarts) die Scans, der Schirm zeigt sie (lokaler Bildschirm, id -1). Nach dem Verbinden geht eine `offline`-Nachricht hinaus, erst `offline_ack` loescht. Server: Etiketten auslagern (nie wieder einbuchen), Produkte als `OfflineScan` unter "Nachtragen" auf der Startseite. Druckergebnisse ohne Verbindung werden nachgereicht |
| Vollbildmeldung beim Ein-/Auslagern | `proto.toast_voll()`: ein `toast` mit `voll` (Titel, Farbe, Zeilen, Dauer – alles vom Server, `FARBE_EIN` grün, `FARBE_AUS` rot). Fähigkeit `vollbild`; ältere Firmware zeigt den Text als Streifen, nach dem Einlagern bekommt sie nichts (der Streifen läge auf den Knöpfen). Berührung/Taste schließt nur (`Screen::dismissFull()`), der nächste Scan ebenso |
| Tipp ohne sichtbare Reaktion | `Screen::setBusy()` nach Tipp/Scan: ab 350 ms Balken unter der Statusleiste, nach 10 s "Server antwortet nicht". Ohne Verbindung sagt ein Tipp das sofort |
| MHD vom Foto (Handy) | Lokal im Container: `services/mhd_ocr.py` (RapidOCR/ONNX, `requirements-ocr.txt`, im Dockerfile `rapidocr_onnxruntime --no-deps` wegen opencv-headless). Handy zeigt Live-Kamera mit Zielrahmen und schickt nur den Ausschnitt, etwa jede Sekunde (`POST /api/mhd/foto`); nach 6 s ohne Treffer einmal mit `ki: true` (Claude, falls eingerichtet). Welche Zahl das MHD ist, entscheidet `mhd_finden()` (Hinweiswort vor spaetestem Datum, Uhrzeit/Charge/Barcode nie); Umrechnung `dates.mhd_aus_teilen()`. Ganze Fotos verlieren kleinen Flaschendruck - deshalb der Rahmen. Gelesen wird gestuft bis zum ersten Datum: original → `punkte` (Nadeldruck: dunkle Punkte per `erode` 3×3 zu Strichen, ohne das sieht das Modell Joghurtdeckel nicht) → `punkte grob` (halbe Groesse, fuer grosse Punkte von nah) → gedreht nach Datums-Bruchstuecken/Hauptrichtung → ±90° (Datum hochkant zum Text, More-Sirup) → nur `gruendlich` (Einzelfoto, Testseite) feste Winkel, hoechstens 10 s. Punkte liest die Erkennung als "·"/":" - bei drei Teilen erlaubt, ".01.2028" (Tag verloren) gilt nie als Monat/Jahr. Datum ohne Jahr ("MHD 31.10.") nur zweistellig, mit Hinweiswort bis 4 Zeilen davor oder 2 danach, nie direkt hinter einer Charge ("261007 23.04" ist eine Uhrzeit) (`dates.mhd_ohne_jahr`) - "1,15 g" las sich als "1.1". Monat/Jahr hinter "BBE:" gilt, hinter einem Trenner mit verlorenem Tag nicht (`_tag_verloren`). Nullen mit Mittelpunkt liest die Erkennung als 9/8 - bei unmoeglichem Datum genau eine gueltige Lesart mit 0 (`_nullen`). Die Rangfolge nimmt nur Hinweise **davor**, sonst gewinnt ein Herstelldatum. Beschriftet sich ein Datum selbst als Nicht-MHD (`_KEIN_MHD`: EFD/eingefroren, hergestellt, abgepackt …, im Text davor oder als kurze Zeile darueber, `_beschriftung()`), ist es nie Treffer – auch nicht in spaeteren (gedrehten) Durchgaengen derselben Aufnahme; steht nur so ein Datum im Rahmen, sucht die Kamera weiter (Tiefkuehlware: Kopfzeile "haltbar bis (MHD)/Eingefroren am (EFD)" ueber "EFD: …"). Ein Datum zwischen Charge und Uhrzeit in derselben Zeile ("L285/02/12.10.2026/11:45:18", `_zeitstempel()`) ist der Abfuell-Stempel: es erbt keinen Hinweis von der Zeile darueber und gilt nur, wenn sonst kein Datum da ist (`stempel` in den Kandidaten) - die Erkennung sortiert die kleine Zeile gern direkt unter "mindestens haltbar bis", vor das grosse MHD. "03 07 27" mit Leerzeichen gilt, "030727" nur allein auf der Zeile. Ein MHD liegt hoechstens 90 Tage zurueck (`mhd_aus_teilen`) - verwackelt wird "2026" gern zu "2025". Zum Debuggen: System → "MHD-Erkennung testen" (`POST /api/mhd/test`, `mhd_ocr.pruefen()`): Fotos oder Live-Kamera, alle gelesenen Zeilen mit Sicherheit, alle Kandidaten, Zeit, optional KI, Download als ZIP (`ergebnisse.json` + je Test das Bild, das der Server bekam; `web/js/zip.js`, ohne Kompression, ohne Bibliothek). Kamera mit Zielrahmen steht **einmal** in `web/js/mhdkamera.js` (Handy und Testseite) - sonst testet man etwas anderes, als laeuft. Einstellung `mobil.mhd_nach_scan` (System → Handy, kommt ueber `GET /api/mhd`): nach einem Barcode oeffnet die Kamera von selbst, Knopf "Ueberspringen" (`endeText`) |
| PDF417/DataMatrix an Frischfleisch (GS1) | `services/gs1.py`: `lesen(code)` erkennt GS1-Elementketten (Symbologie-Kennung `]L2`/`]d2`/… wird entfernt; FNC1 als GS **oder** `]` – Tastatur-Scanner schicken Strg+] als `]`, das im GS1-Zeichensatz nicht vorkommt) und GS1 Digital Link. Nur mit GTIN (01/02) **und** mindestens einem weiteren Element, sonst bleibt der Code ein gewöhnlicher. Liefert `ean` (GTIN-14 ohne führende 0) für die Produktsuche, `mhd` (17 vor 15 vor 16, Tag 00 = Monatsende), Menge aus 310x (g), 315x (ml) oder 30 (St.), `charge` (10), `preis` (392x). Terminal (`_scan_barcode`): Entwurf mit MHD (im Gefrierschrank über `_einfrieren`) und Menge, `Draft.mhd_aus_code` überspringt die Datumsabfrage (`_mhd_schritt()` statt fest `ENTER_DATE` – nach Produkt, Sorte und Name); Handy: `POST /api/inventory/scan` → `gs1`, Maske übernimmt MHD („aus dem Code“) und Menge, MHD-Kamera entfällt. Handy-Kamera liest zusätzlich `pdf417`/`data_matrix` (BarcodeDetector nur, was `getSupportedFormats()` meldet; ZXing PDF_417/DATA_MATRIX) |
| Letztes Etikett nachdrucken | `workflow.letztes_etikett()` (juengster Druckauftrag mit Artikel dahinter - Test/Messstreifen zaehlen nicht, je Haushalt) + `workflow.nachdrucken()` (einziger Weg fuer Nachdrucke, auch `/reprint/{label}`). Terminal: Kachel "Nachdruck" und "Nochmal drucken" nach dem Speichern, druckt am eigenen Terminal; Handy: Reiter Einlagern, `POST /api/labels/reprint-last` |
| Menge und Etikettenzahl verwechselt | „Menge“ (`draft.quantity` + Einheit der Vorlage) ist, was in **einer** Packung steckt, `count` die Zahl der Etiketten = Packungen. 2 Packungen zu je 3 Wuerstchen = 2 Etiketten mit "3 St." |
| Vorlage am Handy löschen | Nach links wischen (`wischen(card, aktion)` in `mobile.html`, ab 90 px) oder im Formular. `vorlageLoeschen()` löscht sofort, „Rückgängig“ in der Meldung legt sie per `POST /api/templates` mit allen Angaben neu an (neue Nummer). Das rote Feld ist erst beim Wischen sichtbar (`.wischt`), sonst schimmert es an den runden Ecken durch |
| Handy Einlagern: Vorlage schnell finden | Auf der Kategorien-Seite Suche über **alle** Kategorien (Treffer mit ihrer Kategorie, leeres Feld zeigt wieder die Kacheln). In der Kategorie oben Suche (Name, Marke, Sorte; ohne Treffer nimmt „Ohne Vorlage“ den Suchbegriff als Namen) und „⭐ Oft genutzt“: bis `EIN_OFT` = 5 Vorlagen mit mind. 2 Einlagertagen im letzten halben Jahr (`GET /api/templates/oft` → `inventory.oft_eingelagert()`, je Haushalt, Events `add` nach Name). Gezählt werden **Tage**, nicht Etiketten – zehn Packungen auf einmal sind ein Einkauf |
| Gleiche Produkte stehen x-mal in der Liste | Handy (Inventar/Ablaufend) und Verwaltung gruppieren ueber `gruppieren()` in `web/js/api.js`: gleicher angezeigter Name, Marke, Einheit, Haushalt. Kopf mit Anzahl, Summe, Orten und fruehestem MHD, aufgeklappt die einzelnen Packungen mit ihren Aktionen. Das Terminal gruppiert selbst in `_screen_inventory` |
| Safari fragt bei jedem Scan nach der Kamera | Jeder neue `getUserMedia` fragt bei "Fragen" erneut. Deshalb holt alles die Kamera ueber `web/js/kamera.js`: ein Strom je Seite, nach Gebrauch nur pausiert (`track.enabled = false`), beendet erst nach 60 s (Safari) bzw. 30 min (Web-App vom Home-Bildschirm - dort gilt Safaris Website-Erlaubnis nicht und laesst sich nicht fest erteilen; beim Verbergen bleibt der Strom dort stehen); ZXing bekommt `stream.clone()`, weil sein `reset()` die Spuren beendet. Ganz ohne Abfrage nur ueber die Safari-Einstellung der Website (Kamera: Erlauben) |
| Mengen in kg/l, Summen falsch, "1l" aus der Produktdatenbank nicht uebernommen | Gespeichert wird nur in g/ml/St. (`services/mengen.py`): `normalisieren()` in `add_items`, PATCH und Vorlagen-Schema, Altbestand stellt `db._mengen_umstellen` beim Start um. Angezeigt/gedruckt ueber `mengen.text()` bzw. `mengeText()` in `api.js` - ab 1000 als kg/l. `aus_angabe()` liest die OpenFoodFacts-Menge ("6 x 330 ml" = 330 ml je Packung); Scan-Antwort traegt `menge`/`einheit`, das Terminal setzt sie in den Entwurf |
| Ein haengender Browser friert das Terminal ein | Jeder Sendevorgang hat eine Zeitgrenze (`hub.SEND_TIMEOUT_S`) |
| Mehrere Brother / wo stelle ich was ein | Getrennt: **Etikett** (`brother.layout`, `drehung`, `versatz_mm`, `standardziel`, eigene Maße, Treiberdatei – gilt für WLAN und USB, aufklappbar unter Etiketten → „Brother-Etikett“) und **Drucker** (`brother.drucker` = Liste `{id, name, url, haushalt, etikett, aktiv}`, Karte „Brother-Drucker“, `POST/PATCH/DELETE /api/brother/drucker`). `brother.drucker_liste()` macht aus dem Altbestand (ein Drucker in `url`/`haushalt`/`etikett`/`aktiv`) Eintrag `id "1"`; jedes Speichern der Liste leert `url`, sonst käme er zurück. `fuer_drucker(cfg, d)` = Einstellungen für genau diesen Drucker – damit laufen alle bisherigen Funktionen unverändert. Ziel: `drucker_fuer(cfg, haushalt)` – eigener vor „alle Haushalte“; `durchgang()` gruppiert je Drucker, `payload.drucker` merkt ihn beim Senden (Abgleich fragt denselben Printserver), Tests tragen ihn von Anfang an (`?drucker=`). USB-Brother am Terminal: Etikettensorte in `Device.brother_etikett` (Terminalkarte, leer = Vorschau-Sorte), Haushalt ist der des Terminals. Der serielle ESC/POS-Drucker steht aufklappbar daneben |
| Brother einem Haushalt zuweisen / Haushalt sieht fremde Geräte | Wie ein Terminal: `brother.haushalt` (ein Name, leer = alle; Karte unter Terminals oder Feld unter Etiketten). `brother.gehoert_zu(cfg, haushalt)` entscheidet, ob die Haushaltsansicht ihn sieht (`GET /api/brother/geraet`, `GET /api/brother` → `sichtbar`), `zustaendig()` zusätzlich, ob dort gedruckt werden darf. `GET /api/devices` filtert in der Haushaltsansicht auf `Device.household`; Verwaltung (`/?alle=1`) sieht alles. `haushalte.umbenennen()` zieht `brother.haushalt` nach |
| Etikett soll auf den Brother (WLAN) statt an den Terminaldrucker | Eingerichtet ist er mit `brother.aktiv` + `brother.url` (+ `brother.haushalt`, `brother.zustaendig()`). Wohin gedruckt wird, entscheidet `brother.an_brother(cfg, haushalt, wunsch)`: Wunsch aus „Drucken an“ (`LabelCreate.ziel` / `?ziel=` beim Nachdruck: `brother`/`terminal`, ein gewähltes `device_id` heißt Terminal), sonst `brother.standardziel` – das gilt auch am Terminal und beim Nachdruck. Die Auswahl im Web kommt aus `GET /api/labels/ziele`, Optionen über `zielOptionen()`/`zielVorauswahl()` in `api.js` (Verwaltung und Handy). Dann legen `inventory.add_items()` und `workflow.nachdrucken()` `PrintJob.ziel = "brother"` mit dem **Artikel** als Payload an; gezeichnet wird erst beim Senden (`services/brother.py`, quer: Code rechts, hochkant: wie Hochformat). Das Terminal fasst nur Auftraege mit leerem `ziel` an (`flush_print_queue`) |
| Brother druckt Muell / gar nicht | Grundlage ist die "Raster Command Reference TD-2020" 1.01 (nicht ins Repo – Nutzungsbedingungen). `standard_profil()` folgt ihr: Zeile `g 00h 38h` + 56 Bytes, `Z` nur mit TIFF, TIFF-Zeile > 56 Bytes als ein 57-Byte-Literal, gestanzt `ESC i d` = 0, Endlos ≥ 24 Punkte. Druckbereich quer/laengs aus `DRUCKBREITE`/`DRUCKLAENGE` (51×26 = 382 Pins mittig × 157 Zeilen – je 3 mm Rand an beiden Enden, sonst laeuft es aufs naechste Etikett). Eine `.prn` des Originaltreibers (`brother.analysieren`, `ESC i U` = 129 Bytes Parameter) hat Vorrang: Kopf unveraendert, nur die Zeilenzahl in `ESC i z` neu. Seitlich falsch: `versatz_mm`. Die Zeilen gehen **immer gespiegelt** hinaus (`rasterdaten()`) – ungespiegelt kam am TD-2020A alles seitenverkehrt heraus; die frühere Einstellung `spiegeln` gibt es nicht mehr. Testetikett: höchstens eins wartet (`POST /api/brother/test` liefert sonst `wartet: true`) |
| Brother-Etiketten verrutschen / Lückensensor | Gestanzte Etiketten registriert der TD-2020 **selbst** an der Lücke – Voraussetzung: `ESC i z` mit Medientyp 0Bh und gültiger Breite/Länge (Flags 8Eh), `ESC i d` = 0, Zeilen ≤ Druckbereich. Keine eigene Vorschubrechnung einführen. Vor dem Senden vergleicht `durchgang()` das gemeldete Medium mit `erwartet()`; passt die Rolle nicht (`medium_abweichung`), bleibt der Auftrag `queued` mit Grund, Takt 20 s; bei leerer Printserver-Schlange wird frisch abgefragt (`/api/printer/status`), weil der gemerkte Stand von vor dem Rollenwechsel sein kann |
| Brother-Etikett doppelt / Ergebnis verloren | Versand mit `X-Job-Key` (`lm-<id>-<zeitstempel>`): eine verlorene Antwort wird mit demselben Schluessel wiederholt, der Printserver (ab 0.4.1) liefert den vorhandenen Auftrag. Kennt er Nummer/Schluessel nicht mehr (Neustart), wird der Auftrag `failed` "Ergebnis unbekannt" – nie selbsttaetig nachdrucken, der TD-2020A verwirft Auftraege nach einem Fehler ohnehin |
| Brother aus – Etiketten gehen verloren / scheitern nach 10 min | Die Warteschlange liegt **hier** (Datenbank), nicht im Printserver (RAM, 24 Plätze, gibt nach `PRINT_QUEUE_WAIT_PRINTER_S` = 10 min auf). `durchgang()` schickt nichts, solange `/api/status` den Drucker nicht `ready` meldet (`DRUCKER_AUS`), und höchstens `MAX_UNTERWEGS` = 2 zugleich. Gibt der Printserver einen Auftrag mit `attempts` 0 auf oder kennt ihn nach einem Neustart nicht mehr, während er zuletzt nur `queued`/`waiting` war (`payload.brother.zustand`), kommt er per `_zurueck()` wieder in die Schlange – mit neuem `X-Job-Key` (`payload.versand`), sonst lieferte der Printserver den aufgegebenen als „duplicate“ |
| Brother: mehrere Etiketten kommen nur im Schneckentempo, Aufträge rot „nicht bestätigt“ | Der TD-2020A meldet über USB womöglich nie einen Status. Printserver ab 0.5.4 merkt sich das („stumm“): keine Abfragen vor dem Auftrag, nach dem Senden nur 4 s Warten statt 20 s – nur das erste Etikett einer Serie dauert ~26 s. Er meldet dann `unknown` mit „reports no status“; `_abgleichen()` macht daraus `done` mit Hinweis „gesendet – Drucker meldet keinen Status“. Anderes `unknown` bleibt `failed` |
| Brother: Etiketten oder Endlosband / Druckereinstellungen | `brother.medium`: `drucker` (wie gemeldet), `etiketten` (gestanzt, `laenge_mm` = Etikettlänge) oder `endlos` (`laenge_mm` = Länge je Etikett, Zeilen = Länge − 2 × 3 mm Rand). Meldet der Drucker Endlosband, gilt die eingetragene Länge als Länge je Etikett (`mit_medium`). Was im Drucker selbst gespeichert ist, geht über `GET/PATCH /api/brother/druckereinstellungen` → Printserver `/api/printer/settings` (ab 0.4.2, statische Befehle `ESC i X …` der P-touch-Template-Referenz): Befehlsmodus (empfohlen Raster), Druckpriorität, 180°, Stoppposition, Wiederholung nach Fehler (empfohlen aus). Druckdichte, Stromsparen, Sensoren und das Papierformat haben keinen dokumentierten Befehl – Brother-Tool bzw. Treiberdatei mit `ESC i U` |
| Brother: Etikettensorte wählen / neue Sorte dazu | `brother.etikett` = Schlüssel aus `services/brother_vorlagen.json` (51×26, 50×30, 40×50, 40×60, 57×32 – Kopf aus Druckdateien des Brother-Treibers, inkl. `ESC i U w` mit Medieninformation), `treiberdatei` (selbst eingelesen) oder leer (dann `medium`/Maße). `brother.vorlage(cfg)` liefert das Profil; Vorlagen gehen vor `mit_medium`. Neue Sorte: `.prn` mit dem Treiber drucken, mit `brother.analysieren()` lesen, `vorschau` weg, in die JSON. „Hoch“/„Quer“ im Treiber ändern den Kopf nicht – das ist unser `drehung`. `medieninfo()` liest aus `ESC i U`: Pins links frei [6..7], Druckbreite [8..9], Zeilen [10..11] (nicht dokumentiert, an allen fünf Sorten gegen Tabelle 2.3.5 geprüft); `rasterdaten()` legt das Bild dorthin statt mittig. In der Oberflaeche gibt es Medium/Breite/Laenge nur bei „keine Vorlage“ (`.brother-manuell`), sonst zeigt `brotherSorteZeigen()` die Masse der Sorte |
| Brother-Etikett anders aufbauen / Marke fehlt | `brother.layout`: `standard` (bisher, ohne Marke) oder A–E aus `services/brother_layouts.py` (klassisch, balken, raster, tabelle, hochkant) – alle mit Name, Marke, MHD, Menge, Ort, Einlagerdatum, QR. F–I (stufen, kopf, spalten, ecke) mit Haushalt und Sorte einzeln, nach Wichtigkeit Produkt > MHD > Sorte > Menge > Haushalt > Ort > Einlagerdatum (Reihenfolge der `Eintrag`-Liste = was zuletzt wegfaellt). Auswahl steht fest in `index.html` – neues Layout dort als `<option>` nachtragen. "Alle Layouts testen" (`POST /api/brother/test/layouts`) druckt je Layout ein Musteretikett (`brother.MUSTER`, Kennung im Namen) auf der eingestellten Sorte; hochkant gelesen nur Standard und E (`layouts_zum_testen`), hoechstens ein Satz wartet. Hochkant gelesen gilt ausser bei `standard` immer `hochkant`. Passt etwas nicht, schrumpft `_stapel()` erst alle Schriften gemeinsam und laesst dann Optionales von hinten weg; der Code faellt nie unter Modul 3 (`_code_min`) |
| Drucker am Terminal: keiner / seriell / USB | Je Terminal `Device.drucker` (`keiner`, `seriell` = ESC/POS wie bisher, `usb` = Brother am USB-OTG) und `Device.usb_scanner`, Karte unter Terminals, reist in der config der **eigenen** Verbindung (`config_fuer_geraet(cfg, sess)`). Ohne Drucker kein Druckziel (`workflow.drucker_online()` statt `hub.online_ids()`). Bei `usb` baut der Server das Raster mit `brother.auftrag_bauen` und schickt es als `usbdruck`-Stuecke (`USB_STUECK` 8 KB, base64, `teil`/`letzter`); Messstreifen/ESC-POS-Tests gehen dort nicht. Firmware: `src/usb/UsbHost` im Hauptloop gepollt (Zeitgrenze 0, keine Tasks), ein Geraet ohne Hub – Druckerklasse 7 per Bulk-OUT oder Tastatur-Scanner (HID-Bootbericht, US-Belegung, Enter/Tab oder 200 ms Pause beendet den Code, `source: "usb"`). Host an = USB-Konsole stumm; ein bereits laufender Host geht erst mit Neustart aus (`settings.usbHost`, NVS `usb`). Anschluss 3.5B: Leiste Pin 6/8 (D−/D+), 5 V Pin 2, GND Pin 4 – das Terminal muss den Drucker nicht speisen, ein Scanner braucht die 5 V. Einstellungen im USB-Brother (Druckpriorität usw., Terminalkarte → „Einstellungen im Drucker“): `POST /api/brother/usb-einstellungen?device_id=` baut dieselben `ESC i X`-Bytes wie der Printserver (`brother.einstellung_befehl`) und schickt sie als `usbdruck` mit **negativer** Auftragsnummer – die Firmware meldet dafür kein `print_result`, kein Druckauftrag ist betroffen. Nur setzen, nicht lesen (die Firmware liest kein Bulk-IN) |
| Was muss weg? / Verbrauchsstatistik | `services/verbrauch.py`: `wochenplan()` (aktive Artikel bis Ende **nächster** Woche: Abgelaufen, Heute, Morgen, Wochentage bis Sonntag, „Nächste Woche“; `GET /api/inventory/wochenplan`) – Übersicht und Handy „Ablaufend“. `statistik()` rechnet aus den **ausgelagerten Artikeln** (`removed_at`, nicht aus Events – die verfallen nach 180 Tagen), `GET /api/inventory/verbrauch?tage=`. „Weggeworfen“ = ausgelagert mit Grund `weggeworfen` (Knopf 🗑 in Übersicht und Handy), „nach dem MHD“ = sonst erst nach dem Datum heraus; `import` zählt nie. Der MHD-Bericht beginnt mit „Zuerst weg:“ (drei nächste) |
| Übersicht-Kachel führt ins falsche Inventar / Filter weg nach Neuladen | Ziele mit Filter heißen `inventory?frist=bald&location=…` (`showPage`). Nur ein Ziel **mit** „?“ setzt die Filter, der Reiter lässt sie stehen; `loadInventory()` schreibt sie per `replaceState` in die Adresse, `hashchange` liest Lesezeichen. `frist` (`bald`/`abgelaufen`) filtert serverseitig in `GET /api/inventory` |
| Seitennavigation / Einstellung finden | `seitenNavBauen()` baut auf Etiketten, Stammdaten, Terminals, System links (schmal: Leiste oben) ein Verzeichnis aus den `h2` der Karten – neue Karten erscheinen von selbst. Die Suche oben (`#einst-q`, Taste `/`) durchsucht `label.field` (Text, Hinweis, `data-setting`-Schlüssel), Überschriften und `summary` aller Seiten; `hinspringen()` öffnet umgebende `<details>` |
| Haltbarkeitsbalken | `mhdBalken()`/`mhdAnteil()` in `api.js`: Anteil von Einlagerdatum bis MHD, der schon vorbei ist – Inventar, Übersicht, Handy |
| Sprachassistent (Home Assistant) | `POST /api/sprache/{bestand,ablauf,auslagern,etikett}` (`services/sprache.py`, Anmeldung `Authorization: Bearer <SPRACHE_TOKEN>` oder wie die Oberfläche). Jede Antwort hat `antwort` (zum Vorlesen) und `status` `info`/`frage`/`bestaetigen`/`erledigt`. Geführt wird vom Server, der Zustand reist mit dem Aufrufer: bei `frage` stehen `fehlt`/`optionen`, bei `bestaetigen` die `werte`, die mit `bestaetigt: true` zurückkommen – erst dann wird angelegt (über `api.labels.etiketten_anlegen`, derselbe Weg wie im Web). MHD gesprochen: `mhd_lesen()` („morgen“, „in 5 Tagen“, „8. November“, „kein“), leer = Vorschlag aus Vorlage/Kategorie, im Gefrierschrank verlängert wie am Terminal. Auslagern nimmt das früheste MHD, Grund `sprache` bzw. `weggeworfen`. HA-Seite: `deploy/homeassistant/lebensmittel_lager.yaml` (ein `rest_command`, vier Skripte für ein LLM-Assist) |
| Brother-Etiketten blass / Pause zwischen Etiketten | `brother.pause_s` (Etiketten → Brother-Etikett, 0–60 s, gilt für WLAN und USB): mit Pause geht nur **ein** Etikett zugleich hinaus, das nächste erst, wenn die Pause nach dem letzten fertigen um ist (`brother.pause_rest`, gemerkt je Drucker in `_zuletzt_fertig`, Schlüssel `wlan:<id>` bzw. `usb:<device_id>`). WLAN: `_durchgang_drucker` setzt dann `platz` auf 1 bzw. 0, der Dienst fragt alle 2 s wieder. USB: `flush_print_queue` schickt eins, `on_print_result` merkt „fertig“, `_spaeter_flushen()` plant den nächsten Durchgang nach Ablauf der Pause |
| Freitext-Etiketten (ohne Bestand) | Seite `/freitext` (`web/freitext.html`, Links in Verwaltung und Handy, auch `/h/<id>/freitext`), API `api/freitext.py`: `GET /api/freitext` (Ziele, Stile), `POST /vorschau`, `POST /drucken`. Gezeichnet in `services/freitext.py` (`**fett**`, `# ` = größere Zeile, Stile `freitext.STILE`; Schrift per Binärsuche so groß wie möglich, `ueberlauf` wenn's nicht passt), gedreht/gerastert wie jedes Brother-Etikett (`brother.freitext_bild`, eigene `drehung`: auf der Seite nur die Knöpfe ▭ quer = `keine` (Standard) und ▯ hochkant = `links`, in einer Reihe mit Fett und Ausrichtung). Druckauftrag mit Label `FREITEXT`, Text in `payload.freitext`: WLAN = `ziel "brother"` + `payload.drucker`, USB = fest an `device_pk` des Terminals (`_usb_daten` zeichnet). Am seriellen ESC/POS-Drucker scheitert so ein Auftrag mit Meldung. Zuletzt Gedrucktes merkt sich nur der Browser (localStorage) |
| Brother-Dienst | `brother.start()` in der Lifespan, Takt 2 s solange offen, sonst schlaeft er bis `brother.anstossen()` (nach dem **commit** aufrufen) oder 60 s. Printserver nicht erreichbar: Fehler steht am Auftrag, Versuche zaehlen nicht. Tests stellen den Printserver per `brother._transport` (httpx-MockTransport) nach |

## Entwicklungsregeln

* Arbeitszweig ist `claude/lebensmittelscanner-redesign-vto9sg`.
* Commits auf Deutsch: präziser Betreff, Begründung im Rumpf.
* Tests laufen ohne Hardware – neue Fachlogik bekommt einen Test in
  `server/tests/`.
* Kein `--no-verify`, kein Force-Push.
