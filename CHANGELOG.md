<!--
=============================================================================
NAVODILO ZA PRIHODNJE POSODOBITVE / FORMAT VNOSOV V CHANGELOG.md
Ob vsakem večjem razvojnem koraku ali commitu dodajte nov datiran razdelek
NA VRH te datoteke (takoj pod črto `---`) v naslednji predlogi:

## [YYYY-MM-DD] — Kratek opis mejnika

### Dodano (`Added`)
- ...

### Izboljšano (`Changed / Improved`)
- ...

### Popravljeno (`Fixed`)
- ...

### Prizadeti moduli (`Modules`)
- `modul1.py`, `modul2.py`
=============================================================================
-->

# Dnevnik sprememb (`CHANGELOG.md`)

Kronološki pregled razvoja geodetske spletne platforme **GeoSat Plan**, urejen po datumih (najnovejše spremembe na vrhu) po zgledu standarda *Keep a Changelog*.

---

## [2027-01-02] — Popravek iskanja ARSO LiDAR blokov (`TM_500_110`), GURS Kataster stavb (`WFS`), poenoten SVF (`50 % / 75 %`), tekoč ETA in uskladitev vremenskega pasu

### Dodano (`Added`)
- **GURS Kataster stavb (`SI.GURS.KN:STAVBE`) preko javnega WFS 2.0.0 (`gnss_plan.py`, `app.py`):** samodejno vzporedno združevanje manjkajočih stavb v Sloveniji z OSM (z oceno višine iz `VISINA_H2 - VISINA_H1` oz. `STEVILO_ETAZ × 3,0 + 2,5 m`, sicer `7,0 m`, in deduplikacijo prekrivanj) ter neobvezni sloj `🏛️ GURS Kataster stavb (obrisi)` (privzeto izklopljen) v `LayerControl`.
- **Trajni predpomnilnik rešenih ARSO blokov in 15-minutni cooldown nedelujočih virov (`lidar_gurs.py`):** razrešeni bloki (`b_11..b_38`) se shranjujejo v `/tmp/geosat_arso_block_cache.json`, nedosegljivi sekundarni viri (`evode.gov.si`, `GURS WCS`) pa se začasno preskočijo brez 15–20 s zakasnitev.

### Izboljšano (`Changed / Improved`)
- **Pretočno branje velikih `.laz` listov po kosih (`lidar_gurs.py`):** branje oblaka točk po blokih (`500.000` točk na kos preko `laspy.open(...).chunk_iterator`) z neposrednim izrezom na `±radius_m` ter dvig omejitve datoteke s `65 MB` na `180 MB`, kar omogoča zanesljivo obdelavo gostih listov (npr. `TM_500_110.laz`, `108 MB`) znotraj `1 GB RAM` omejitve Streamlit Cloud.
- **Natančen izbor sekanih LiDAR listov (`±350 m`) (`lidar_gurs.py`):** izbor temelji na strogem preseku `[E−r, E+r] × [N−r, N+r]` z izločitvijo robnih pasov `< 5 m`, razvrstitvijo po prekrivni površini in omejitvijo na največ `4` dejansko sekane liste (nikoli več `6` odvečnih listov).
- **Tekoče napredovanje korakov `3/4` in `4/4` ter monotoni ETA (`gnss_plan.py`, `app.py`):** podkoraki v `fetch_sentinel2_obstacle_mask` (`52 % → 60 % → 72 %`), SVF mreža (`75 % → 82 %`), SGP4 (`83 % → 90 %`) in DOP (`91 % → 96 % → 100 %`) preprečujejo zastoj na `72–73 %` in poskakovanje ETA navzgor.
- **Jasna ločitev geometrije stojišča in dnevnih vremenskih pogojev (`field_conditions.py`, `app.py`):** zelena kartica jasno prikazuje `🧭 Geometrija stojišča (ovire/DOP): <ocena> (<točke>/100)`, rdeči pas pa pri padavinah izpiše `🔴 Današnji pogoji (<datum>): ODSVETOVANO zaradi padavin (<X,X> mm/dan)`.

### Popravljeno (`Fixed`)
- **ARSO LiDAR `TM_500_110` (`b_22` proti lažni napaki `b_14 HTTP 404`) (`lidar_gurs.py`):** odpravljen predčasen prekinjen prenos zaradi `65 MB` meje in slepo nadaljevanje zanke na napačne bloke; dodan vzporedni `HEAD` pregled preostalih blokov `b_11..b_38` ob resničnem `404` ter prednostno branje delujočega `gis.arso.gov.si`.
- **Poenoten razredni razpon SVF brez vrzeli (`gnss_plan.py`, `app.py`, `field_conditions.py`):** poenotena 3-razredna delitev na `≥ 75 %` (Odprto nebo), `50–75 %` (Delno ovirano) in `< 50 %` (Ovirano), da vsota vedno znaša `100,0 %` brez vrzeli `45–50 %`.
- **Enotna količina padavin in slovnično pravilen zapis (`field_conditions.py`, `app.py`):** vremenska kartica in pas pripravljenosti vedno bereta isto kanonično vrednost `precip_mm` (popravljen tudi zastarel ključ `gnss_lat`/`gnss_lon` → `gnss_sta_lat`/`gnss_sta_lon`), popravljen stavek v `Močne padavine (<X.X> mm/dan) otežujejo terensko izmero.`

### Prizadeti moduli (`Modules`)
- `lidar_gurs.py`, `gnss_plan.py`, `field_conditions.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-29] — Obnovitev čistega kvadratnega `±350 m` SVF sloja (brez temno sivih blokov streh) in uskladitev praga `45 %`

### Popravljeno (`Fixed`)
- **Obnovljen čist kvadratni `±350 m` SVF sloj (`gnss_plan.py`, `app.py`):** odstranjena krožna maska (`r = 350 m`) in privzeti pikselasti temno sivi bloki streh (`#334155`), da karta znova prikazuje neprekinjeno celotno `±350 m` območje v 3 jasnih barvah (odprto nebo `≥ 75 %`, delno ovirano `45–75 %`, ovirano `< 45 %`).
- **Usklajen prag SVF brez vrzeli `45–50 %` (`app.py`):** poenoten prag za večpotje (`svf_v < 45.0`) s 3-razredno legendo SVF (vsota razredov = `100 %`).
- **Ohranjene vse dobre izboljšave:** enoklikni prenos PDF elaborata + dodelan `Slika 1` Skyplot, `0,5 s` vrstica napredka/ETA, ohranitev zooma karte pri menjavi podlag ter notranje talno filtriranje za *Predlagano najboljšo odprto točko* (nikoli ne pristane na strehi).

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-29] — Ločeno maskiranje streh v SVF, enoklikni PDF elaborat, 0,5 s ETA vrstica napredka in ohranitev zooma karte

### Dodano (`Added`)
- **Ločeno maskiranje stavb/streh v sloju SVF + stikalo za strešna stojišča (`gnss_plan.py`, `app.py`):** piksli stavb in ravnih streh (`obs_cls == 2` / `osm_bldg > 2 m` / povišane nevegetacijske strukture LiDAR `nDSM > 2,5 m`) se privzeto izrišejo s temno sivo diagonalno šrafuro (`#334155`, razred 4 — *Stavba / streha, ni talno stojišče*), dodano pa je stikalo `🏢 Prikaži SVF tudi na strehah stavb` (privzeto izklopljeno) za uporabnike, ki načrtujejo strešne GNSS točke.

### Izboljšano (`Changed / Improved`)
- **Krožni izrez SVF sloja (`r = 350 m`) in zaščita predlagane točke na tleh (`gnss_plan.py`, `app.py`):** SVF `ImageOverlay` je po novem gladko obrezan v krog z mehkim 14 m robom (brez ostrih pravokotnih rezov čez polja), kandidatna polja za *Predlagano najboljšo odprto točko* pa strogo izključujejo strehe (`~roof_mask & obs_h <= 1,5 m`).
- **Enoklikni prenos PDF elaborata (`app.py`):** dvokorakovni gumb (*Generiraj* → *Prenesi*) je zamenjan z enojnim `st.download_button("📄 Prenesi PDF elaborat (.pdf)", data=callable)` (leni klic brez upočasnjevanja ponovnih izrisov).
- **Izboljšana berljivost `Slika 1` Skyplota v ozkih mestnih kanjonih (`pdf_elaborat.py`):** nežno krožno glajenje izrisane obrobe maske ovir (brez vpliva na dejanske geodetske matrike), tanjše tirnice (`lw=1,2`), večkandidatno razmikanje PRN oznak v ozkem zenitu ter širši izris (`width_mm=124`).

### Popravljeno (`Fixed`)
- **Zamrznjena vrstica napredka (`0 s`) in nerealna `ETA` (`gnss_plan.py`, `app.py`):** dolgi omrežni klici (LiDAR, Copernicus DEM, OSM/Sentinel-2) se zdaj spremljajo z zanko `concurrent.futures.wait(..., timeout=0.5)` z `0,5 s` osveževanjem pretečenega časa, začetna `ETA` pa uporablja realistično oceno + glajeno zgodovino v `st.session_state`.
- **Skok zooma karte na `5 km` ob preklopu na `Ortofoto GURS (0,25 m)` (`map_overlay.py`, `app.py`):** odstranjena omejitev `max_zoom=11` na spodnji satelitski podlagi (zdaj `max_zoom=21`, `max_native_zoom=18` na vseh podlagah), tako da Leafletov `_updateZoomLevels()` pri menjavi podlag nikoli več ne zmanjša zooma na `11`.

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `pdf_elaborat.py`, `map_overlay.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-29] — Čist PDF Skyplot (±60 min + PRN), 360° `.zip` SMTP/gost uvoz, sloj LiDAR na karti, GURS DOF & SIGNAL

### Dodano (`Added`)
- **Opcijsko pošiljanje 360° `.zip` paketa z resnično MIME priponko prek SMTP (`ar_skyview.py`, `app.py`):** dodane funkcije `is_smtp_configured()`, `build_360_package_email_message(...)` in `send_360_package_email_smtp(...)` ter razširljivo polje `📧 Pošlji .zip paket na e-pošto` z jasnim pojasnilom o omejitvi `mailto:` kadar SMTP ni nastavljen.
- **Viden uvoz 360° terenskega paketa (`.zip`) tudi za goste (`app.py`):** dodan `st.file_uploader` (`📂 Uvozi 360° terenski paket (.zip) s telefona`) neposredno na vrh razdelka *Shranjeni terenski zajemi* pred preverjanjem prazne galerije, kar omogoča takojšen uvoz in prenos v `📍 Ena točka`.
- **Sloj `🗻 GURS/ARSO LiDAR (1 m relief / nDSM)` na Leaflet karti (`lidar_gurs.py`, `gnss_plan.py`, `app.py`):** dodana funkcija `build_lidar_relief_ndsm_overlay_png(...)` (hillshade + višinsko obarvani objekti nDSM), ki se ob aktivnem LiDAR-ju samodejno doda kot preklopljiv sloj v `LayerControl`.

### Izboljšano (`Changed / Improved`)
- **Pregleden PDF polarni Skyplot (`pdf_elaborat.py`):** namesto prenatrpanih 24-urnih sledi zdaj izriše čisto okno `±60 min` okoli sredine optimalnega termina #1 (ali referenčne epohe) s prelomi krivulj čez `0°/360°` in ob prekinitvi vidnosti, poudarjenimi pikami satelitov (`s=45`) z neprekrivajočimi PRN oznakami (`G12`, `E05`, `R08`, `C19`) in umirjenim senčenjem ovir (`alpha=0.22`).
- **Transliteracija šumnikov v imenu PDF elaborata (`pdf_elaborat.py`, `app.py`):** dodana funkcija `transliterate_slovenian_filename(...)` (`č→c, š→s, ž→z`), da `GNSS stojišče` postane `..._GNSS_stojisce_...pdf`.
- **Visokokontrastne oznake `Postaje SIGNAL (GURS)` (`app.py`):** zamenjani bledi krožci z izrazitimi `DivIcon` rumenimi trikotniki in temno značko `SIGNAL · <koda> (<razdalja> km)`.
- **Dvosmerna razlaga sloja `Zaznane spremembe` (`app.py`):** posodobljene oznake slojev v `LayerControl` in opis pod karto (*Novogradnja (oranžna): prej ni bilo → sedaj je · Posek/odstranitev (rumena): prej je bilo → sedaj ni več*).

### Popravljeno (`Fixed`)
- **Prazne bele ploščice GURS DOF ob oddaljitvi (`map_overlay.py`):** `add_gurs_dof_basemap` zdaj uporablja `min_zoom=12`, `fmt="image/png"`, `transparent=True` ter nizkopovečavno satelitsko podlago Esri (`max_zoom=11`) spodaj, da oddaljitev na 10–20 km nikoli več ne prikaže praznega belega platna.
- **Zaostreni pragovi zaznave sprememb (`gnss_plan.py`):** v `compute_dynamic_change_detection` zaostreni pragovi (`NDBI > 0.20`, `NDVI < 0.12`, `binary_opening`, min. površina komponente `>= 60 m²`), v `fuse_lidar_with_osm_and_s2` pa zahteve `p_total >= 4`, `p85 < 1.8 m` in `p95 < 2.5 m`, kar odpravlja lažne oranžne površine na asfaltu in stadionih.

### Prizadeti moduli (`Modules`)
- `pdf_elaborat.py`, `ar_skyview.py`, `lidar_gurs.py`, `map_overlay.py`, `gnss_plan.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-29] — Popravek `NameError` (`import time`) in popolna statična revizija nedefiniranih simbolov (`F821`/`F823`)

### Popravljeno (`Fixed`)
- **Odpravljen `NameError: name 'time' is not defined` ob kliku izračuna GNSS (`app.py`):** dodana manjkajoča vrhnja uvoza `import time` in `import io` v `app.py` (odpravlja napako na časovniku ETA vrstice napredka ter pri CSV izvozu `C/N0` / `MP1`).
- **Odpravljene vse ostale skrite napake `F821` po celotnem repozitoriju (`ruff check --select F821,F823 .` → 0 napak):**
  - `lidar_gurs.py`: shranjen `n_points_cropped = int(px_c.size)` pred sprostitvijo `del px_c, py_c` v `process_lidar_pointcloud`.
  - `app.py`: popravljeni sklici `create_bbox_from_center` → `bbox_from_point_wgs84`, `WS_AI` → `"ws_ai"` (`pending_workspace`) ter `gnss_elev_mask`/`gnss_obs_date`/`gnss_consts_sel` → `gnss_cutoff`/`gnss_date`/`gnss_consts` v 360° kupolnem pregledovalniku.
  - `ai_pomocnik.py`: definiran slovar `SENSOR_META` za GEE obvestila ter uporabljen `plan.get("lang", "sl")` v `build_analysis_context_dict`.

### Prizadeti moduli (`Modules`)
- `app.py`, `lidar_gurs.py`, `ai_pomocnik.py`, `CHANGELOG.md`

---

## [2026-12-29] — Večlistno nalaganje GURS/ARSO LiDAR na mejah listov, konstelacijski PDF Skyplot, slovenska terminologija in napredek v živo z ETA

### Popravljeno (`Fixed`)
- **Manjkajoči sosednji GURS/ARSO LiDAR listi na mejah 1×1 km listov (`lidar_gurs.py`, `gnss_plan.py`):**
  - Neodvisna razrešitev bloka `b_XX` za **vsak** zahtevani list posebej (`tile_blocks` + dinamični predpomnilnik `_RESOLVED_TILE_BLOCK_CACHE`), samodejni poskus sosednjih blokov ob `HTTP 404` ter vzporedni prenos do 4 listov (`ThreadPoolExecutor(max_workers=4)`) z 1 ponovnim poskusom ob prehodnem timeoutu / `HTTP 503` in dopolnjevanjem manjkajočih robnih listov z `gis.arso.gov.si` pri delnem prenosu z `evode.gov.si`.
  - Stroga deduplikacija `_deduplicate_tile_status(required_tiles, downloaded_codes)`, ki zagotavlja, da sta seznama `loaded_tiles` in `missing_tiles` povsem disjunktna (noben list se ne more več hkrati pojaviti v obeh sporočilih), ter takojšnje sproščanje surovih točkovnih polj z `gc.collect()` za 1 GB RAM varnost.
- **Slovenska geodetska terminologija (`field_conditions.py`, `report_generator.py`, `pdf_elaborat.py`):**
  - Angleški izraz `residuals` v opozorilu `POGOJNI POGOJI` (`Kp ≥ 4,0`) zamenjan z natančnim slovenskim besedilom: *»Povišana ionosferska aktivnost (Kp = 4.0): preverite kakovost fiksacije (RTK Fix) in ostanke opazovanj na terenu.«* ter usklajeni slovenski napisi *»Kot odseka«* v HTML in PDF elaboratu.

### Izboljšano (`Changed / Improved`)
- **Konstelacijsko obarvani polarni Skyplot v PDF elaboratu (`pdf_elaborat.py`):**
  - Namesto gostega zelenega oblaka točk se zdaj vsaka aktivna konstelacija riše s čistimi orbitalnimi loki v standardnih barvah (**GPS** `#2563EB`, **GLONASS** `#EA580C`, **Galileo** `#059669`, **BeiDou** `#7C3AED`), subtilnimi rdečimi točkami za zakrite dele za masko ovir, referenčnimi pikami satelitov z oznakami PRN (`G12`, `E05`, `R08`, `C19`) ter spodnjo legendo s povprečnim številom vidnih satelitov po konstelaciji.
- **Hitrejši izračun in vrstica napredka v živo z ETA (`app.py`, `gnss_plan.py`, `field_conditions.py`):**
  - Vzporedni prenos Copernicus DEM med prenosom GURS/ARSO LiDAR ter vzporedni prenos `NOAA Kp` + `Open-Meteo` v `build_field_conditions_bundle`.
  - Nova 4-stopenjska vrstica napredka `st.progress(pct)` s prikazom pretečenega časa (`Pretečeni čas: X s`) in dinamične ocene preostalega časa (`Ocena do konca: ~XX s`) ter jasen indikator pri generiranju A4 PDF elaborata (`~2–4 s`) izključno iz predpomnjenih podatkov seje.

### Prizadeti moduli (`Modules`)
- `lidar_gurs.py`, `gnss_plan.py`, `field_conditions.py`, `pdf_elaborat.py`, `report_generator.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-28] — Popravki Terenskega AR SkyView (kvaternionski SLERP, 2D BFS maska, 2-nivojski 360° zenitni zajem, ločena AR slika in drsnik Animacije)

### Popravljeno (`Fixed`)
- **Popolna odprava zasuka v zenitu (`components/ar_skyview/index.html`):** Eulerjevo glajenje zamenjano z eksaktnim enotskim kvaternionom W3C (`q_dev = q_z(α) · q_x(β) · q_y(γ) · q_z(-screenAngle)`), zamrznitvijo iOS magnetnega odmika pri naklonu `pitch_deg >= 40°` (krožni filter `0,03`), neposrednim Android True-North kvaternionom in polkrožno varno interpolacijo `slerp(q_smooth, q_world, 0.25)` ter strogimi 3D vektorskimi projekcijami brez Eulerjevih bližnjic.
- **Odprava navpičnega rdečega pasu na živi maski ovir (`components/ar_skyview/index.html`):** naivni stolpčni pregled od vrha zamenjan z **2D BFS poplavljanjem povezanega neba** (ocena neba iz 75.–95. percentila zgornjih 55 % kadra, sejanje iz zgornjih 35 %, 3-px morfološko zapiranje in 5-px medianino glajenje rumene linije horizonta).
- **Ločena `AR slika` vs. `Čista slika` in resničen `SVF` v galeriji (`components/ar_skyview/index.html`, `ar_skyview.py`):** tako posamezni zajem (`📸`) kot vsi sektorji vodenega 360° zajema zdaj shranijo ločeni `_clean.jpg` (čista kamera) in `_ar.jpg` (kamera + maska ovir + sateliti + tirnice + telemetrija) ter dejansko izmerjeni `ar_svf_pct` (z nadomestnim prekrivalom prek `sky_photo.py` za starejše pakete).
- **Vidnost drsnika `▶ Animacija` in gumb `✕` za zapiranje 360° vrstice (`components/ar_skyview/index.html`):** dodan gumb `✕` za zaprtje vodenega 360° načina ter čisto zlaganje drsnika animacije (`bottom: 112px`, `z-index: 18`) nad 360° vrstico, tako da je časovni drsnik vedno viden.

### Izboljšano (`Changed / Improved`)
- **2-nivojski polni zenitni 360° zajem (`components/ar_skyview/index.html`, `sky_photo.py`, `ar_skyview.py`):** za objektiv `1×` dodanih **12 tarč** (8 na horizontu `28°` + 4 zgornje `66°`), za `0,5×` **7 tarč** (6 na horizontu `35°` + 1 zenitna `82°`, s poskusom preklopa na fizični ultra-širokokotni objektiv prek `zoom` / `enumerateDevices()`), zgodnje sestavljanje že po horizontu ter polna 3D projekcija in mehko zlivanje zgornjih posnetkov (`el = 55°..90°`) v `stitch_multi_sky_photos(..., photo_pitch_overrides=...)` brez prazne luknje v zenitu.

### Prizadeti moduli (`Modules`)
- `components/ar_skyview/index.html`, `ar_skyview.py`, `sky_photo.py`, `CHANGELOG.md`

---

## [2026-12-25] — Dinamični izvoznik celotnega GNSS geodetskega elaborata v nativni A4 PDF (`pdf_elaborat.py`)

### Dodano (`Added`)
- **Nativni A4 PDF generator z Unicode podporo (`pdf_elaborat.py`, `report_generator.py`, `requirements.txt`):**
  - Dodana knjižnica `fpdf2>=2.7.9` s samodejnim iskanjem pisav `DejaVuSans.ttf` / `DejaVuSans-Bold.ttf` (prek `matplotlib.font_manager`, deluje na Linux/Streamlit Cloud in Windows) za popoln izpis slovenskih šumnikov (`č, š, ž, Č, Š, Ž`) in geodetskih simbolov (`°, ±, σ, Δ, ≥, ≤`) ter samodejnim čiščenjem barvnih emojijev.
  - `detect_available_pdf_sections(context)` in `build_gnss_pdf_elaborat(context, selected_sections=None, lang="sl") -> bytes`: dinamično zaznavanje in samodejna vključitev **izključno dejansko opravljenih analiz** brez praznih poglavij ali zlomljenih tabel (naslovna/povzetek stojišča `D96/TM` + `WGS84`, terenski pogoji `SIGNAL` / `Kp` / vreme, 3D model ovir + `SVF` + polarni **Skyplot**, 24-urni `PDOP` & sateliti graf + **Top 3 optimalna okna**, **RINEX** validacija z matriko zmede, **`C/N0`** analiza in graf po elevaciji, **`MP1`** dvofrekvenčna večpotnost, tabela **občutljivosti kota odseka (`5°–30°`)**, **primerjalna tabela več stojišč**, **`Qxx`** izravnana geodetska mreža ter samodejno sintetiziran **`Zaključek in priporočila`**).
  - Vgrajeni vektorsko-ostri `150 DPI` grafikoni (`matplotlib` `Agg` z eksplicitnim `plt.close(fig)` za varnost pri 1 GB RAM): polarni Skyplot z masko ovir, 24-urni graf `PDOP` + število satelitov (z označenim `#1` optimalnim oknom) in `C/N0` proti elevaciji.
- **Uporabniški vmesnik (`app.py`, `i18n.py`):**
  - Nov panel **`📄 Izvoz celotnega GNSS elaborata (PDF)`** v Delovnem prostoru 4 (`📍 Ena točka` ter v načinu `🏗️ Avtomatska mreža okoli objekta (Qxx)`): vnos imena projekta, zložljiv seznam potrditvenih polj za prilagoditev vključenih poglavij, zelena oznaka aktivnih poglavij, gumb na klik **`📄 Generiraj in prenesi PDF elaborat (.pdf)`** in gumb za prenos z velikostjo v KB.

### Prizadeti moduli (`Modules`)
- `pdf_elaborat.py`, `report_generator.py`, `app.py`, `i18n.py`, `requirements.txt`, `README.md`, `CHANGELOG.md`

---

## [2026-12-25] — Avtomatski iskalnik optimalnih GNSS terminov (`Top 3`) in izvoz v koledar (`RFC 5545 .ics`)

### Dodano (`Added`)
- **Optimizator optimalnih časovnih oken in čisti Python `.ics` generator (`field_conditions.py`):**
  - `find_optimal_survey_windows(...)`: drseče okno nad obstoječimi 24-urnimi nizi `PDOP` in števila satelitov (z opcijsko integracijo urnega vremena `Open-Meteo` in `NOAA Kp` napovedi), sestavljena geodetska ocena `0–100` (`🟢 Odlično` / `🟡 Dobro` / `🟠 Pogojno`), pohlepna izbira **Top 3 neprekrivajočih se terminov** (z najmanj `15 min` ločitve) ter samodejno luščenje slabših intervalov (`avoid_intervals`, kjer je `< 4 sat.` ali `PDOP > 5`).
  - `build_survey_window_ics(...)`: standardni **RFC 5545 (`.ics`)** generator (`\r\n`, `UTF-8`, `DTSTART`/`DTEND` v UTC, `GEO:lat;lon`, `LOCATION` z `WGS84` + `D96/TM`, podroben `DESCRIPTION` s PDOP/SVF/sateliti/vremenom/Kp/SIGNAL in povezavo Google Maps ter 30-minutnim opomnikom `VALARM`).
- **Integracija v Delovni prostor 4 → Zavihek 3 (`app.py`, `i18n.py`):**
  - Zeleni prosojni pas (`rgba(34, 197, 94, 0.12)`) na 24-urnem DOP grafu za vizualno označitev `#1` najboljšega termina.
  - Nov odsek **`🗓️ Optimalni termini izmere (Top 3) + koledar (.ics)`** z izbiro želenega trajanja (`30 / 60 / 90 / 120 / 180 min`), 3 preglednimi karticami z gumbom **`📅 Dodaj v koledar (.ics)`** ter opozorilnim pasom za termine s slabšo geometrijo.
- **Geodetski elaborat (`report_generator.py`):** samodejno vključena tabela **Top 3 priporočenih terminov izmere** in opozorilo `avoid_intervals` v HTML (tisk/PDF) in Markdown izvoz.

### Prizadeti moduli (`Modules`)
- `field_conditions.py`, `app.py`, `report_generator.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-25] — Primerjalna analiza več stojišč (`Multi-Station Benchmark`) z grupiranim Plotly grafom ter `CSV` / `LaTeX (booktabs)` izvozom

### Dodano (`Added`)
- **Primerjalni zapisi in izvozniki za poglavje rezultatov (`rinex_validation.py`):**
  - `extract_station_benchmark_record(...)`: lahki povzetek posameznega GNSS/RINEX stojišča (`< 1 KB`: `SVF`, povprečna višina ovir, `PDOP`, `Točnost`, `F1`, `C/N0 prosto nebo`, slabljenje ob robu, delež šibkih signalov, `MP1 RMS skupno / ob ovirah`, `Cutoff`, časovni žig).
  - `build_benchmark_csv(records)` (`UTF-8 BOM`) in `build_benchmark_latex(records, caption=...)` (čista tabela `booktabs` z odebeljeno najboljšo vrstico `\textbf{...}` in oznako `—` za manjkajoče opcijske metrike).
- **Panel **`📊 Primerjalna analiza več stojišč (za poglavje rezultatov)`** v Delovnem prostoru 4 → Zavihek 4 (`app.py`, `i18n.py`):**
  - Shranjevanje do `12` scenarijev (npr. *Odprto polje*, *Park / gozd*, *Mestni kanjon*) v `st.session_state["station_benchmark_list"]` s samodejno trajno hrambo po uporabniku (`data/users/<username>/station_benchmarks.json`) ter uvozom/izvozom `.json` za goste.
  - Interaktivni 4-stolpčni primerjalni Plotly graf (`SVF [%]`, `F1 [%]`, `Povp. C/N0 [dB-Hz]`, `MP1 RMS [m]`) pri `≥ 2` stojiščih, upravljanje vrstic (odstrani izbrano / počisti vse), gumbi za prenos **`.csv`**, **`.tex`**, **`.json`** in predogled LaTeX kode za kopiranje v Overleaf.

### Prizadeti moduli (`Modules`)
- `rinex_validation.py`, `app.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-25] — Dvofrekvenčna analiza kodne večpotnosti RINEX (`MP1`) s polarnim `|MP1|` Skyplotom in detekcijo zdrsov faze

### Dodano (`Added`)
- **Enoprehodna dvofrekvenčna ekstrakcija `MP1` in statistika večpotnosti (`rinex_validation.py`):**
  - Izbor dvofrekvenčnih trojic `(P1, L1, L2/L5)` po konstelacijah v glavi RINEX 3/4 (`G: C1C/L1C/L2W..`, `E: C1X/L1X/L5X/L7X`, `C: C2I/L2I/L7I`, `R: C1C/L1C/L2C/L2P`) in RINEX 2 (`C1/P1, L1, L2`) neposredno v obstoječem enoprehodnem pretočnem parserju (`parse_rinex_obs`), z natančnimi nosilnimi frekvencami (`GPS/Galileo/BeiDou/GLONASS`) in standardno TEQC kombinacijo $\text{MP}_1 = P_1 - \Phi_1 - \frac{2}{\alpha - 1}(\Phi_1 - \Phi_2)$.
  - Samodejno deljenje na zvezne sledilne loke (`_detrend_mp1_arcs`: prelom ob časovni vrzeli `> 60 s` ali zdrsu faze `|ΔMP1| > 5,0 m`, minimalno `≥ 5` epoh na lok) z odstranitvijo srednje vrednosti loka (izničenje neznanih faznih dvoumnosti) in varnim prehodom (`has_multipath = False`) za enofrekvenčne RINEX datoteke.
  - Nova funkcija `compute_multipath_analysis(...)`: skupni `MP1 RMS`, `P95`, delež visoke večpotnosti (`> 0,5 m`), 3-conska analiza (`Prosto nebo`, `Rob ovire`, `Za oviro`), `5°` elevacijski in `15°` azimutni profil, tabela po konstelacijah ter redčenje točk (`≤ 12.000`).
- **Vizualizacija v Delovnem prostoru 4 → Zavihek 4 (`app.py`, `i18n.py`):**
  - Nov razdelek **`📡 Analiza večpotnosti signala (Multipath MP1)`** s 4 KPI kazalniki, interaktivnim **polarnim `|MP1|` Skyplotom** (`YlOrRd`, `0,0–1,5 m`) nad 3D masko ovir, dvoosnim azimutnim grafom `MP1 RMS vs. višina ovir`, tabelo po konstelacijah ter izvozom **`📥 Prenesi MP1 analizo (.csv)`**.
- **Geodetski elaborat (`report_generator.py`):** samodejno vključen razdelek **`Analiza večpotnosti (MP1)`** v HTML (tisk/PDF) in Markdown izvoz.

### Prizadeti moduli (`Modules`)
- `rinex_validation.py`, `app.py`, `report_generator.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-25] — Spremljanje morja (`SST`, valovanje, tokovi, `Sentinel-3`, `SMOS/SMAP`) in onesnaženosti zraka (`Sentinel-5P TROPOMI` + `CAMS Europe`)

### Dodano (`Added`)
- **Nov modul `ocean_air.py` (100 % brezplačni javni API-ji brez ključev, strogi časovni limiti in varnost 1 GB RAM):**
  - `fetch_air_quality_cams(lat, lon, days=3)`: urni podatki **Copernicus CAMS Europe** (`Open-Meteo Air Quality`, 10 km): $\text{PM}_{2.5}, \text{PM}_{10}, \text{NO}_2, \text{O}_3, \text{SO}_2, \text{CO}$ in evropski indeks kakovosti zraka **`EAQI`** (s 24-urno statistiko in barvnim statusom).
  - `fetch_marine_conditions(lat, lon, days=3)`: urni podatki **Open-Meteo Marine** (temperatura morja `SST`, višina/smer/perioda valov, hitrost morskega toka), samodejno zaznavanje kopenskih lokacij (`is_marine = False`) in strokovna opomba o satelitski slanosti **`ESA SMOS / NASA SMAP`** (`25–40 km` piksel, kontekst Jadrana / Tržaškega zaliva).
  - `search_sentinel5p_and_sentinel3_stac(...)`: hitra STAC poizvedba za nedavne satelitske prehode **Sentinel-5P TROPOMI** (`sentinel-5p-l2-netcdf`) in **Sentinel-3 (`SLSTR` / `OLCI`)** ter pomočnik `landsat_st_b10_to_celsius(dn_array)` (`DN × 0,00341802 + 149,0 − 273,15`) za 100 m obalno termalno `SST/LST`.
- **Integracija v Delovni prostor 1 (`app.py`, `i18n.py`):**
  - Nov razširljiv panel **`🌊 Morje (temperatura, slanost) in 🌫️ Onesnaženost zraka (Sentinel-5P / CAMS)`** z dvema podzavihkoma, 4 KPI karticami, interaktivnima 72-urnima Plotly grafoma, seznamoma prehodov `Sentinel-5P`/`Sentinel-3`, izvozom `.csv` in 1-klik gumbom **`📍 Preskoči na slovensko obalo (Piran)`** pri kopenskih lokacijah.

### Prizadeti moduli (`Modules`)
- `ocean_air.py`, `app.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-25] — Analiza občutljivosti kota odseka (`5°–30°`) v RINEX validaciji z izvozom `CSV` in `LaTeX (booktabs)`

### Dodano (`Added`)
- **Vektoriziran izračun občutljivosti kota odseka in izvozniki (`rinex_validation.py`):**
  - Enoprehodni zajem kompaktnih `float32` polj od `≥ 5°` v `compare_prediction_with_rinex` (brez ponovnega branja datoteke RINEX, `< 0,5 s`, minimalna poraba RAM).
  - Nova funkcija `compute_cutoff_sensitivity_analysis(val_result, cutoffs=(5, 10, 15, 20, 25, 30))`: izračuna matriko zmede (`TP/TN/FP/FN`, `Točnost`, `F1`), povprečno in minimalno število satelitov, delež izpada (`< 4` sat.), `PDOP` (`PDOP ≤ 3`), po potrebi `C/N0` (`Povp. C/N0`, delež šibkih `< 32 dB-Hz`) ter samodejno priporoči optimalni kot odseka (`recommended_cutoff_deg`).
  - Nova izvoznika za akademske publikacije: `build_sensitivity_csv(...)` (`UTF-8 BOM`) in `build_sensitivity_latex(...)` (čista tabela `booktabs` z odebeljeno priporočeno vrstico `\textbf{...}`).
- **Prikaz v Delovnem prostoru 4 → Zavihek 4 (`app.py`, `i18n.py`):**
  - Nov razdelek **`📈 Analiza občutljivosti kota odseka (5°–30°)`** s priporočilnim pasom, dvoosnim Plotly grafom (`F1` & `Točnost` na levi osi, `PDOP` & `Povp. št. satelitov` na desni osi + navpična oznaka optimalnega kota), tabelo, gumboma za prenos **`.csv`** in **`.tex`** ter predogledom LaTeX kode za kopiranje v Overleaf.
- **Geodetski elaborat (`report_generator.py`):** dodan razdelek **`Analiza občutljivosti kota odseka (5°–30°)`** v HTML (tisk/PDF) in Markdown izvoz.

### Prizadeti moduli (`Modules`)
- `rinex_validation.py`, `app.py`, `report_generator.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-25] — Interaktivni 3D prikaz GNSS stojišča, 3D ovir in satelitskih žarkov (`scene_3d.py`)

### Dodano (`Added`)
- **Nov modul `scene_3d.py` (Plotly WebGL 3D ENU, `< 15 MB` RAM, 60 FPS):**
  - `build_gnss_3d_scene(...)`: lokalna 3D ENU scena (`X = Vzhod`, `Y = Sever`, `Z = Višina`, `aspectmode="data"` `1:1:1`) z gladkim terenom (`go.Surface`, `≤ 48 × 48`), združenimi 3D prizmami stavb v eni sami sledi `go.Mesh3d` (`#B91C1C`) in krošenj dreves v eni sami sledi `go.Mesh3d` (`#15803D`, `≤ 56 × 56`), GNSS drogom/markerjem, kompasnim obročem (`N, E, S, W`) ter vidnimi (`LOS`, zelene) in zakritimi (`NLOS`, črtkane rdeče z oznako `x`) žarki satelitov.
  - Samodejni nadomestni 3D prikaz (`_build_horizon_curtain_traces`): kadar 3D rastrske mreže niso prisotne (npr. način *Samo fotografija* ali AR 360°), izriše prosojno 3D cilindrično steno maske horizonta na `R = 60 m`.
  - Pomočnik `extract_local_3d_grids_from_gnss_result(...)`: izreže lokalno območje `±120 m` okoli stojišča iz `gnss_res["s2_info"]` in ga prevzorči na `≤ 56 × 56`.
- **Integracija v Delovni prostor 4 → `Ena točka` → Zavihek 2 (`app.py`, `i18n.py`):**
  - Nov `@st.fragment` odsek **`🧊 Interaktivni 3D prikaz stojišča, ovir in žarkov`** z drsnikom **`Ura dneva (3D žarki)`** (`00:00–23:45`, korak `15 min`), potrditvenim poljem **`Prikaži zakrite žarke (NLOS)`**, živim kazalnikom (`Vidni / Zakriti / PDOP`) ter gumbom za izvoz PNG v visoki ločljivosti (`scale=2`).

### Prizadeti moduli (`Modules`)
- `scene_3d.py`, `app.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-25] — Izvoz geodetske mreže za CAD (`DXF` v `D96/TM` z elipsami `Qxx`), kontrolerje (`Leica/Trimble CSV`), `KML 2.2` in `.zip` paket

### Dodano (`Added`)
- **Nov modul `network_export.py` (čisti Python brez dodatnih zunanjih odvisnosti, 1 GB RAM varno):**
  - `build_network_dxf(...)`: generator **ASCII DXF R12 (`AC1009`)** v metričnih koordinatah **`D96/TM (EPSG:3794)`** (združljiv z AutoCAD, BricsCAD, Civil 3D in QGIS) s tabelo 7 CAD slojev (`OBJEKT_TLORIS`, `TOCKE_GNSS`, `TOCKE_TAHIMETER`, `VIZURE_VIDNE`, `VIZURE_KROSNJE`, `ELIPSE_POGRESKOV`, `NAPISI`), 36-ogliščnimi povečanimi $Q_{xx}$ elipsami pogreškov (`200× / 500× / 1000×`) z osmi ter napisi.
  - `build_controller_csv(...)`: `UTF-8 BOM` CSV za **Leica Captivate**, **Trimble Access** in **Excel** (`D96/TM` + `WGS84`, kode `GNSS`/`TAH`/`OBJ`, parametri elips $Q_{xx}$ in `SVF`, izbirno ločilo `,` ali `;`).
  - `build_network_kml(...)`: veljaven **KML 2.2** (`WGS84`) z urejenimi mapami (`Stojišča GNSS (G)`, `Stojišča tahimeter (M)`, `Objekt izmere`, `Optične vizure`).
  - `build_network_export_zip(...)`: 1-klik `.zip` paket z `mreza_D96TM.dxf`, `tocke_kontroler_D96TM.csv`, `mreza_navigacija.kml` in `README_IZVOZ.txt`.
- **Integracija v Delovni prostor 4 → `Več točk / Območje izmere` (`app.py`, `i18n.py`):**
  - Nova izvozna vrstica **`📐 Izvoz geodetske mreže za CAD in teren (D96/TM)`** v načinu **`Avtomatska mreža okoli objekta (Qxx)`** (4 gumbi: `.dxf`, `.csv`, `.kml`, `.zip` + izbirnika merila elips in ločila CSV) ter hitri izvoz `.dxf` / `.csv` / `.kml` v ročnem večtočkovnem načinu (ko je vnesena vsaj 1 točka).

### Prizadeti moduli (`Modules`)
- `network_export.py`, `app.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-25] — Terenski pogoji: mreža `SIGNAL` (GURS), živi `NOAA Kp` indeks, vreme `Open-Meteo` in geodetski `Go/No-Go` panel

### Dodano (`Added`)
- **Nov modul `field_conditions.py` (100 % brezplačni javni API-ji brez ključev, 1 GB RAM varno):**
  - Katalog 16 slovenskih stalnih GNSS postaj **`SIGNAL`** (`LJUB`, `MARI`, `CELJ`, `KOPR`, `NOVM`, `KRAN`, `MSOB`, `NGOR`, `SLGR`, `POST`, `CRNO`, `KOCE`, `BOVE`, `LEND`, `ORMO`, `IBIS`) s funkcijo `find_nearest_signal_stations(lat, lon, n=3)` (geodetska razdalja `WGS84` v km, azimut in zastavica `in_slovenia_coverage`).
  - Živi geomagnetni **`NOAA SWPC` planetarni `Kp` indeks** (`fetch_noaa_kp_index()`: zadnjih 24 ur opazovanj + 3-dnevna napoved, NOAA lestvica `G0–G5`) in lokalno vreme **`Open-Meteo`** (`fetch_field_weather(lat, lon, target_date)` do 14 dni naprej) s strogim `timeout=5 s`, predpomnjenjem (`ttl=1800 s`, `max_entries=16`) ter elegantnim prehodom brez napak ob nedosegljivosti omrežja.
  - Transparentni *a priori* geodetski estimator `compute_geodetic_readiness(...)`: ocena natančnosti enobaznega RTK in mrežnega RTK/VRS (`SIGNAL`) `σ_HZ / σ_V`, priporočeno minimalno trajanje statične GNSS seje (`min_static_min`) in semafor pripravljenosti **`GO` / `CAUTION` / `NO_GO`** z jasnimi geodetskimi razlogi (SL/EN).
- **Integracija v Delovni prostor 4 (`app.py`, `i18n.py`):**
  - Nov panel **`📡 Terenski pogoji: mreža SIGNAL, ionosfera (Kp) in vreme`** v načinu `Ena točka` s semaforjem, 4 KPI kazalniki, razširljivo tabelo 3 najbližjih postaj `SIGNAL`, interaktivnim Plotly stolpčnim grafom 24h + 3-dnevne napovedi `Kp` ter vremenskim povzetkom.
  - Opcijski sloj **`📡 Postaje SIGNAL (GURS)`** v Leaflet `LayerControl` (`show=False` privzeto, da zemljevid ostane čist).
- **Geodetski elaborat (`report_generator.py`):** samodejno dodan razdelek **`Terenski pogoji (SIGNAL, Kp ionosfera, a priori ocena)`** v HTML (tisk/PDF) in Markdown izvoz.

### Prizadeti moduli (`Modules`)
- `field_conditions.py`, `app.py`, `report_generator.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-25] — Analiza jakosti signala RINEX (`C/N0` / SNR), polarni `C/N0` Skyplot nad 3D masko ovir in integracija v Geodetski elaborat

### Dodano (`Added`)
- **Enoprehodna ekstrakcija `C/N0` (`S*`) in analiza slabljenja po conah ovir (`rinex_validation.py`):**
  - Prioritetni izbor stolpcev `S1C > S1X > S1W > S1P > S2I > S1L` (RINEX 3/4) in `S1 > S2` (RINEX 2) v veljavnem fizikalnem območju `5–65 dB-Hz` z elegantnim prehodom (`has_cn0 = False`) za datoteke brez `S*` stolpcev.
  - Nova funkcija `compute_cn0_analysis(...)`: klasifikacija opazovanj v 3 geodetske cone (**Prosto nebo** `> +5°`, **Rob ovire / difrakcija** `±5°`, **Za oviro / NLOS ali krošnje** `< -5°`), izračun slabljenja `attenuation_edge_db` in `attenuation_behind_db`, elevacijski profil (`5°` razredi `0°–90°`), azimutni profil (`15°` sektorji `0°–360°`), tabela po konstelacijah (`GPS, GLONASS, Galileo, BeiDou`) ter samodejno redčenje točk (`≤ 12.000`) za varnost znotraj 1 GB RAM.
- **Vizualizacija `📶 Analiza jakosti signala (C/N0 / SNR)` v Delovnem prostoru 4 → Zavihek 4 (`app.py`, `i18n.py`):**
  - 4 KPI kazalniki (`Povprečni C/N0 prosto nebo`, `Slabljenje ob robu ovir ΔC/N0`, `C/N0 za ovirami`, `Delež šibkih < 32 dB-Hz`), interaktivni **polarni `C/N0` Skyplot** (barvna lestvica `RdYlGn` `24–50 dB-Hz` nad 3D masko ovir + filter konstelacij), vzporedna grafa `C/N0 vs. elevacija` in `Azimutni profil C/N0 vs. višina ovir`, tabela po konstelacijah ter izvoz **`📥 Prenesi C/N0 analizo (.csv)`**.
- **Geodetski elaborat (`report_generator.py`):** samodejno dodan razdelek **`Analiza jakosti GNSS signala (C/N0)`** (HTML + Markdown) s 3-conskimi KPI, tabelo po konstelacijah in geodetsko interpretacijo difrakcije/NLOS tveganja.

### Prizadeti moduli (`Modules`)
- `rinex_validation.py`, `app.py`, `report_generator.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-24] — AI Pomočnik: prehod na `Gemini Helium` z dinamičnim API razreševanjem in celovit revizijski pregled kode

### Dodano / Izboljšano (`Added / Improved`)
- **AI Pomočnik posodobljen na `Gemini Helium` (`ai_pomocnik.py`, `app.py`, `i18n.py`):**
  - `DEFAULT_GEMINI_MODEL` nastavljen na `"gemini-helium"` z dinamičnim razreševanjem prek Google AI Studio `models.list()` (`_pick_best_live_gemini_model`, `resolve_available_model_id`).
  - **Varnostna veriga brez napak 404:** če uporabnikov API ključ še ne izpostavlja `gemini-helium`, pomočnik samodejno izbere najnovejši razpoložljivi hitri model Gemini Flash iz `models.list()` ali varno preklopi po verigi `gemini-helium → gemini-2.5-flash → gemini-2.5-flash-lite → gemini-2.5-pro → gemini-2.0-flash`, pri čemer se dejanski aktivni model čisto prikaže v statusni znački stranske vrstice.
  - Nadomestitev trdo zakodiranih klicev `gemini-3.8-flash` pri nadaljevanju skrajšanih odgovorov z `FAST_GEMINI_FALLBACK_MODEL` (`gemini-2.5-flash`).

### Popravljeno (`Fixed`)
- **Popravek uvoza za pretvorbo D96/TM koordinat v AI Pomočniku (`ai_pomocnik.py`):** odpravljen neobstoječi `from gnss_plan import convert_to_wgs84`, ki je tiho onemogočil branje koordinat oblike `E=504250, N=113200`; nadomeščeno z `geodezija_crs.transform_coords(..., EPSG_D96TM, EPSG_WGS84)`.
- **Popravek SGP4 rezervnega preračuna orbit v RINEX validaciji (`rinex_validation.py`):** odpravljen neobstoječi `from gnss_plan import _teme_to_ecef_matrix`, ki bi ob nedosegljivosti SP3 datotek povzročil `ImportError`; dodan neposredni IAU-82 GMST izračun 3×3 TEME→ECEF rotacijske matrike `_teme_to_ecef_matrix`.
- **Celovit statični in izvedbeni pregled vseh 26 modulov:** potrjeno `py_compile` brez napak, 0 neskladij podpisov klicev med moduli, 100 % skladnost `sl`/`en` ključev v `i18n.py` (brez manjkajočih `t(...)` ključev) ter brezhibna JS sintaksa v `components/ar_skyview/index.html` in 360° pregledovalniku kupole.

### Prizadeti moduli (`Modules`)
- `ai_pomocnik.py`, `rinex_validation.py`, `app.py`, `i18n.py`, `CHANGELOG.md`

---

## [2026-12-24] — Terensko-pisarniški 360° paket (`.zip` izvoz/uvoz) in Interaktivni 360° pregledovalnik kupole s sateliti

### Dodano (`Added`)
- **Prenosljiv 360° terenski paket (`.zip`, telefon → računalnik) (`ar_skyview.py`, `app.py`, `i18n.py`):**
  - **`📦 Prenesi 360° terenski paket (.zip)`** (`export_360_field_package_zip`): zapakira `manifest.json` (`lat, lon, alt_m, captured_utc, planned_date, hfov_deg, svf_pct, mean_obstacle_elev_deg, covered_azimuth_deg, horizon_deg[360], sectors`), čisto `panorama_360.jpg`, `panorama_360_overlay.jpg`, `polar_skyplot.jpg` in vse surove sektorje `raw_sectors/sector_01.jpg ... sector_NN.jpg` (`< 2 MB`).
  - **`📂 Uvozi 360° terenski paket s telefona (.zip)`** (`load_360_field_package_zip` v `Ena točka` → `360° / terenska fotografija neba`): z enim klikom obnovi koordinate, datum, 360° masko ovir (`horizon_deg`), `SVF` in panoramo ter takoj omogoči 24-urno GNSS DOP analizo, Skyplot, primerjavo s 3D modelom in Geodetski elaborat **brez ponovnega sestavljanja**.
- **Interaktivni 360° pregledovalnik kupole (`🌐 Interaktivni 360° pogled s sateliti`) (`ar_skyview.py`, `app.py`):**
  - 60 FPS HTML5 Canvas pregledovalnik (`build_dome_viewer_html`), ki deluje neposredno pod rezultati vodenega 360° zajema in v načinu `Ena točka`: vlečenje z miško/prstom 360° okoli stojišča (`0°–360°`) in navzgor (`0°–90°`), rumena linija obzorja + preklopljivo rdeče senčenje ovir, 24-urni prelet satelitov GNSS (`GPS, GLONASS, Galileo, BeiDou`) s predvajanjem **`▶ Animiraj dan`** (`00:00–23:55`) in samodejnim označevanjem vidnih/zakritih (`✕`) satelitov.

### Prizadeti moduli (`Modules`)
- `ar_skyview.py`, `app.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-24] — Terenski AR SkyView: odprava zenitnega sukanja (> 50°), izbirnik `Datum izmere` in čistejše zgornje nastavitve

### Popravljeno (`Fixed`)
- **Odprava zenitnega sukanja pri visokem naklonu telefona (`EL > 50°–90°`) (`components/ar_skyview/index.html`):**
  - Vsi trije bazni vektorji kamere (`f_world = R*[0,0,-1]`, `r_world = R*[1,0,0]`, `u_world = R*[0,1,0]`) izvirajo neposredno iz polne 3D W3C `Z-X'-Y''` rotacijske matrike s 3D kartezičnim glajenjem in ortonormalizacijo prek `cross(f, u)` (nikoli `cross(f, WorldUp)`).
  - Na iOS se posodabljanje `iosNorthOffset` samodejno **zamrzne pri naklonu `> 50°`** (`pitchDeg <= 50.0`), s čimer šum magnetnega kompasa v zenitu ne povzroča več vrtenja slike; dodan je tudi miren izračun `AZ` pri pogledu naravnost v zenit (`+90°`).

### Izboljšano (`Changed / Improved`)
- **Pravi izbirnik `Datum izmere` in `Konstelacije` v zgornjih nastavitvah AR SkyView (`app.py`):**
  - V `⚙️ Nastavitve datuma, kota odseka in lokacije` dodan pravi koledar `st.date_input("Datum izmere", ...)` (sinhroniziran z `gnss_obs_date`) in `Konstelacije` (`GPS`, `GLONASS`, `Galileo`, `BeiDou`), ki takoj posodobita satelitske tirnice.
  - Odstranjena odvečna drsnika `Vidni kot kamere (HFOV)` in `Simuliran čas [0..1425 min]` iz zgornjega panela (objektiv `1× / 0.5×` je v AR `⚙️ Več`, časovni drsnik pa v `▶ Animacija`).

### Prizadeti moduli (`Modules`)
- `components/ar_skyview/index.html`, `app.py`, `CHANGELOG.md`

---

## [2026-12-24] — Terenski AR SkyView: popravki za Android & iOS (pravi sever, zaklep vlečenja, obvezna kamera za 360°, neposreden gumb Animacija in odprava `AttributeError`)

### Popravljeno (`Fixed`)
- **Odprava `AttributeError` / `TypeError` pri `✅ Sestavi 360° masko` (`ar_skyview.py`, `app.py`):**
  - Dodan manjkajoči parameter `note: str = ""` v `save_field_capture(...)` za goste (`user_dir=None`) ter samodejni `importlib.reload(_ar_mod)` zaščitni mehanizem ob vročem ponovnem nalaganju na Streamlit Cloud.
- **Obvezna in samodejno vklopljena kamera za `🎯 360°` (`components/ar_skyview/index.html`):**
  - Klik na `🎯 360°` samodejno zažene zadnjo kamero in senzorje orientacije; če je kamera zavrnjena ali nedostopna, prikaže opozorilo `📷 Za 360° zajem je potrebna vklopljena kamera.` in prepreči zajem praznega virtualnega neba.
- **Zaklep nenamernega vlečenja prsta pri aktivnih senzorjih (`components/ar_skyview/index.html`):**
  - Kadar so senzorji orientacije aktivni (`🧭 Senzorji`), je dotik/vlečenje platna zaklenjeno (da se `Poravnava severa` nikoli ne zamakne po nesreči); ročno vlečenje deluje izključno v načinu `✋ Ročno`. V nastavitvah (`⚙️`) ostaja drsnik `Poravnava severa [°]` + 1-klik gumb **`↺ Ponastavi (0°)`**.
- **Android Chrome `deviceorientationabsolute` + iOS Safari (`components/ar_skyview/index.html`):**
  - Ko Android Chrome pošlje `deviceorientationabsolute` (`hasAbsoluteOrientation = true`), se relativni dogodki `deviceorientation` prezrejo, tako da Android nikoli ne meša relativnega žiroskopa s pravim magnetnim severom. Na iOS Safari ostaja ohranjena gladka žiroskopska fuzija `iosNorthOffset`.

### Izboljšano (`Changed / Improved`)
- **Čistejši mobilni vmesnik brez skrajšanih napisov in prekrivanja (`components/ar_skyview/index.html`):**
  - Spodnja vrstica poenostavljena na 5 dobro razmaknjenih gumbov (`📷 Kamera`, `🎯 360°`, `📸`, **`▶ Animacija`**, `⚙️ Več`) z neposrednim plavajočim časovnim drsnikom (`⏸ Pavza` · `HH:MM` · `00:00–23:55` · `🔴 V živo`).
  - `🚧 Maska` in `🧭 Senzorji / ✋ Ročno` prestavljena v kompaktno zgornjo vrstico, nad usmerjevalno pasico `360° zajem` (brez prekrivanja), vrstica za zaključek `360°` pa je zdaj enovrstična (`[8/8]` · `↩ Nazaj` · **`✅ Sestavi 360° masko`**).

### Prizadeti moduli (`Modules`)
- `ar_skyview.py`, `components/ar_skyview/index.html`, `app.py`, `CHANGELOG.md`

---

## [2026-12-24] — Terenski AR SkyView: Vodeni 360° zajem obzorja (`🎯 360° zajem`) s ciljnimi krogi, samodejnim zaklepom in takojšnjo 360° masko ovir

### Dodano (`Added`)
- **Vodeni 360° AR zajem (`components/ar_skyview/index.html`):**
  - Nov gumb **`🎯 360° zajem`** v spodnji vrstici AR pogleda, ki v 3D ENU prostoru postavi 6 ciljnih krogov (vsakih `60°` pri `36°` naklona za `0.5×` objektiv) ali 8 ciljnih krogov (vsakih `45°` pri `32°` za `1×` objektiv).
  - Sprotno usmerjanje s puščicami (`◀ Obrni levo`, `▶ Obrni desno`, `▲ Dvigni telefon`, `▼ Spusti telefon`), zeleni zaklep poravnave (`±9°` azimut, `±8°` naklon) s krožnim indikatorjem napredka za samodejni zajem po `0,9 s` mirne drže (ali takojšnji ročni klik na `📸`), gumb **`↩ Razveljavi`** in **`✅ Sestavi 360° masko ovir`**.
  - Stroga varnost za 1 GB RAM: vsak zajet sektor se na odjemalcu stisne na `max 960 px` (JPEG kakovost `0,80`, `~90–140 KB`/sliko).
- **Samodejno sestavljanje 360° panorame in maske ovir (`ar_skyview.py`, `app.py`, `i18n.py`):**
  - Nova funkcija `process_guided_360_capture_batch(...)` v `ar_skyview.py` trajno shrani zajete sektorje in jih s točnimi senzorskimi azimuti ter naklonom takoj posreduje v `sky_photo.stitch_multi_sky_photos(...)`.
  - Takojšnja kartica z rezultati neposredno pod AR oknom: sestavljena 360° panorama zaznanih ovir, polarni Skyplot, 3 KPI (`SVF foto [%]`, `Povprečna višina ovir [°]`, `Pokritost obzorja [°]`) ter 1-klik gumb **`🚀 Odpri to 360° masko v polni GNSS analizi (Skyplot + 24h DOP + Elaborat)`**.

### Prizadeti moduli (`Modules`)
- `components/ar_skyview/index.html`, `ar_skyview.py`, `app.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-24] — Terenski AR SkyView: 3D ENU senzorsko sledenje brez gimbal locka (iOS/Android) in kompakten mobilni vmesnik

### Izboljšano (`Changed / Improved`)
- **3D ENU rotacijska matrika brez gimbal locka in preskokov (`components/ar_skyview/index.html`):**
  - Zamenjana naivna Eulerjeva projekcija s točno W3C `Z-X'-Y''` 3D rotacijsko matriko (`computeCameraBasisFromDeviceOrientation`) in kompenzacijo orientacije zaslona (`screen.orientation.angle`), ki preslika 3D bazne vektorje zadnje kamere `(f_world, r_world, u_world)` v svetovni sistem ENU.
  - **iOS Safari fuzija žiroskopa in magnetnega severa (`iosNorthOffset`):** magnetni odmik iz `webkitCompassHeading` se posodablja z nežnim krožnim nizkoprepustnim filtrom (`0,04`) izključno pri naklonih `< 65°` (stran od zenitnega gimbal locka), kar zagotavlja gladko odzivnost žiroskopa ob ohranjenem pravem magnetnem severu.
  - 3D kartezično glajenje enotskih vektorjev (`0.75 * v_prev + 0.25 * v_new` + ponovna ortonormalizacija) odpravlja preskoke čez `0°/360°`.
  - Neposredna 3D projekcija satelitov, elevacijskih krogov in meridianov prek skalarnih produktov (`vecDot(s_world, basis.r) / cz`, `vecDot(s_world, basis.u) / cz`) natančno podpira nagib telefona v stran (roll) in pogled naravnost v zenit (`+90°`).
- **Kompakten mobilni AR vmesnik (> 82 % neoviranega pogleda kamere) (`components/ar_skyview/index.html`, `app.py`):**
  - Povečana višina AR pogleda (`600 px`), enovrstična zgornja vrstica HUD (`AZ · EL · 🛰️ X/Y · SVF %`) in kompaktna enovrstična spodnja vrstica s 5 gumbi (`📷 Kamera`, pravi preklopnik `🧭 Senzorji: VKLOP / ✋ Ročno`, `🚧 Maska`, okrogel sprožilec `📸` in `⚙️ Nastavitve`).
  - Sekundarne nastavitve (`Občutljivost maske`, `Poravnava severa [°]` + `🧭 Centriraj sever`, `Objektiv 1× / 0.5×`, `🔴 V živo / 🕒 Animacija` s časovnim drsnikom, `📍 Moja GPS lokacija` in `🎥 Snemaj AR video`) prestavljene v izvlečni predal `⚙️`.
  - Parametri nad AR pogledom v Delovnem prostoru 4 (`app.py`) zloženi v kompakten `st.expander("⚙️ Nastavitve datuma, kota odseka in lokacije", expanded=False)` s podporo za posodobitev GPS lokacije iz AR predala.

### Prizadeti moduli (`Modules`)
- `components/ar_skyview/index.html`, `app.py`, `CHANGELOG.md`

---

## [2026-12-23] — Terenski AR SkyView: realnočasovna maska ovir (rdeča/rumena), klasifikacija vidnih/zakritih satelitov in samodejni kompas/žiroskop (pokončno/ležeče)

### Dodano (`Added`)
- **Realnočasovna maska ovir v živo na sliki kamere (`components/ar_skyview/index.html`):**
  - Stikalo **`🚧 Maska ovir: VKLOP / IZKLOP`** (privzeto VKLOPLJENO) in drsnik **`Občutljivost maske`** neposredno v spodnji vrstici AR prikaza.
  - Hitra `160 × 120` segmentacija neba vs. ovir vsakih `120 ms` (ocena prototipa neba iz zgornjih `35 %` kadra z `AR SVF = 0 %`, kadar je cel kader ovira, združeno s svetlostjo, Sobel gradientom, izločanjem toplih streh in zelene vegetacije ter top-down BFS povezano regijo neba + profilom horizonta).
  - Jasen vizualni prikaz na AR platnu: polprosojna **rdeča maska ovir** (`rgba(220, 38, 38, 0.34)`) in izrazita **rumena črta horizonta** (`#FACC15`, `2 px`).
- **Klasifikacija vidnih in zakritih satelitov ter realen HUD (`components/ar_skyview/index.html`):**
  - Vsak projiciran satelit vzorči živo masko ovir (`isScreenPointBlocked`): sateliti na odprtem nebu svetijo v barvi konstelacije z oznako PRN, sateliti za streho/drevesom/zidom pa se prikažejo zatemnjeno rdeče z belim križcem **`✕`** (`zakrit`).
  - Zgornji HUD zdaj realno prikazuje `Vidni v kadru: X / Y · AR SVF: ZZ.Z %` (odpravlja lažnih `100.0 %`).

### Popravljeno (`Fixed`)
- **Samodejni kompas in žiroskop v pokončnem in ležečem načinu (`components/ar_skyview/index.html`):**
  - Samodejna vezava `deviceorientationabsolute` (Android Chrome) in `deviceorientation` ob zagonu komponente ter ob kliku na `📷 Zaženi kamero` / `🧭 Kompas / Žiroskop` (z iOS 13+ `requestPermission()` ob uporabnikovi gesti).
  - Natančen 3D rotacijski izračun smeri zadnje kamere (`-Z_device` v Earth ENU) s kompenzacijo orientacije zaslona `screen.orientation.angle` (`0°`, `90°`, `-90°`, `270°`) in gladkim EMA filtrom.
  - Jasna statusna značka: zelena **`🧭 Senzorji aktivni`** ob veljavnih senzorskih dogodkih oziroma jantarna **`✋ Ročni način (senzorji niso na voljo)`** na napravah brez senzorjev; ročno vlečenje deluje kot fin azimutni popravek brez preglasitve živega sledenja.

### Prizadeti moduli (`Modules`)
- `components/ar_skyview/index.html`, `CHANGELOG.md`

---

## [2026-12-23] — Terenski AR SkyView: zajem fotografij (čista + AR), lokalno snemanje videa, trajna galerija in 1-klik prenos v pisarniško analizo

### Dodano (`Added`)
- **Nov interaktivni AR komponentni modul (`components/ar_skyview/index.html`, `ar_skyview.py`):**
  - Prikaz satelitov GNSS (GPS, GLONASS, Galileo, BeiDou), tirnic, horizonta in azimutne/elevacijske mreže prek kamere v živo s kompasom/žiroskopom (ter namizno simulacijo z vlečenjem miške brez kamere).
  - **`📸 Zajemi in shrani v projekt`:** hkrati stisne in pošlje **dve lahki JPEG sliki** (`max 1280 px`, kakovost `0,82`): čisto sliko brez AR grafike (`clean.jpg`) in dokumentacijsko AR sliko z vodnim žigom (`ar.jpg`), skupaj s popolno telemetrijo (`lat, lon, D96/TM, azimuth_deg, pitch_deg, hfov_deg, ar_svf_pct`).
  - **`🎥 Snemaj AR video (v telefon)`:** 100 % odjemalsko snemanje prek `canvas.captureStream(24)` in `MediaRecorder` (`video/mp4` na iOS Safari, `video/webm;codecs=vp8` na Android/Chrome) z živim števcem `● REC MM:SS` in neposrednim prenosom na telefon brez obremenitve strežniškega RAM-a.
- **Trajna terenska galerija in izvoz (`ar_skyview.py`, `app.py`, `i18n.py`):**
  - `save_field_capture`, `list_field_captures`, `update_field_capture_note` in `delete_field_capture` (za prijavljene uporabnike trajno v `data/users/<username>/field_captures/` z opcijsko GitHub sinhronizacijo; za goste v `st.session_state["guest_field_captures"]`, omejitev `≤ 20` posnetkov).
  - Galerija **`🗂️ Shranjeni terenski zajemi (za delo v pisarni)`** z izbiro `AR slika` / `Čista slika`, koordinatami `D96/TM` + `WGS84`, opombami točk, izvozom **`.zip`** (`clean.jpg`, `ar.jpg`, `telemetry.csv`) in 1-klik gumbom **`🔬 Odpri izbrane zajeme v pisarniški GNSS analizi (Ena točka)`**, ki ohrani zajeti `lat`, `lon`, `azimuth_deg`, `pitch_deg` in `hfov_deg`.

### Popravljeno (`Fixed`)
- Uvožen `propagate_gnss_constellations` v `_render_ws_gnss_ar_skyview_mode` (`app.py`) z izrisom `±60 min` tirnic satelitov, tako da AR SkyView takoj ob odprtju prikaže vse vidne satelite (GPS, GLONASS, Galileo, BeiDou) tudi pred prvim izračunom `Ena točka`.

### Prizadeti moduli (`Modules`)
- `components/ar_skyview/index.html`, `ar_skyview.py`, `app.py`, `i18n.py`, `README.md`

---

## [2026-12-20] — Opcijska podpora za satelite PlanetScope (3 m / `PSScene` in Planet Basemaps)

### Dodano (`Added`)
- **Nov lahki odjemalec `planet_api.py` za Planet Labs (`PSScene` 3 m + `Basemaps`):**
  - Razreševanje ključa `PLANET_API_KEY` po prioriteti: `st.session_state["planet_api_key_override"]` → `st.secrets` → okoljska spremenljivka `PLANET_API_KEY`, ter hitro preverjanje povezave (`check_planet_connection`, `timeout=6`, predpomnjenje 300 s).
  - Iskanje metapodatkov prek **Planet Data API v1** (`search_planet_scenes`, `search_planet_scenes_status`) z `GeometryFilter`, `DateRangeFilter`, oblačnostjo in samodejnim ponovnim poskusom brez `PermissionFilter` za E&R/predogledne račune.
  - Takojšen **XYZ Tile sloj** (`tiles.planet.com`) brez obremenitve RAM-a za Leaflet/Folium ter pomnilniško varno branje izreza po AOI (`fetch_planet_aoi_bands`, `rasterio` oknjeni dostop, omejeno na `≤ 768×768 px`) za 4-kanalni izračun **RGB**, **False-Color (NIR, R, G)**, **NDVI** in **NDWI**.
- **Integracija v uporabniški vmesnik (`app.py`, `i18n.py`, `README.md`, `.streamlit/secrets.toml.example`):**
  - Zložen razdelek v stranski vrstici **`🛰️ PlanetScope (3 m) — opcijsko`** (stanje ključa iz Secrets/ENV/seje, gumb za test povezave ali začasen vnos ključa za sejo).
  - Dodan senzor **`PlanetScope (3 m — Planet)`** v delovnem prostoru 1 (`Posnetki, analize in relief`), pri čemer ostaja **`Sentinel-2 L2A`** privzet.
  - Opcijski sloj **`🛰️ PlanetScope 3 m (svež posnetek)`** (`show=False`) v `LayerControl` karte GNSS odprtega neba samo takrat, ko je veljaven ključ nastavljen.

### Izboljšano (`Changed / Improved`)
- Popolnoma varen, nevsiljiv preklop nazaj na brezplačne senzorje (`Sentinel-2 L2A`, `Landsat C2 L2`, `Sentinel-1 SAR`, `GURS DOF 0,25 m`, `Esri`): brez `PLANET_API_KEY` (ali ob napaki/kvoti) nobena obstoječa funkcionalnost ne vrže napake in ni dodatnih API klicev.
- Delovni prostor 2 (`Časovne vrste`) varno ostaja na `STAC_SENSOR_KEYS` brez napak ob izbiri PlanetScope v delovnem prostoru 1.

### Prizadeti moduli (`Modules`)
- `planet_api.py`, `app.py`, `i18n.py`, `README.md`, `.streamlit/secrets.toml.example`

---

## [2026-12-18] — Sferična predprojekcija nagnjenih `0,5×` posnetkov pred 2D NCC ujemanjem in ločena obvestila za EXIF poravnavo

### Izboljšano (`Changed / Improved`)
- **Sferična projekcija v `(azimut, elevacija)` trak pred 2D ujemanjem (`_project_pinhole_to_spherical_strip` in `stitch_multi_sky_photos` v `sky_photo.py`):**
  - Vsak navzgor nagnjen ultra-širokokotni (`0,5× / 14 mm`) posnetek se pred izračunom 2D NCC ujemanja najprej reproducira iz točne 3D pinhole geometrije v sferični pas `(d_az, el)` (enako tudi pri končni projekciji na panoramo), zato navpična drevesa in fasade ne ležijo več poševno in se prekrivajoči pari zanesljivo ujamejo.
- **Ločeno obvestilo za temne posnetke in EXIF kompas (`app.py`, `sky_photo.py`):**
  - Svetli oblačni dnevni posnetki nikoli več ne sprožijo lažnega opozorila `Zaznan temnejši posnetek`; kadar poravnava temelji samo na EXIF kompasu (`0` vizualnih parov), se izpiše nevtralno obvestilo `Poravnava temelji na EXIF kompasu`.

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `app.py`

---

## [2026-12-17] — Pogoj `NCC ≥ 0,35` za vertikalni zamik `dy`, višji privzeti naklon `0,5×`, nočna segmentacija neba in opozorilo za šibko svetlobo

### Dodano (`Added`)
- **Samodejni nočni / mrakovi način segmentacije (`_segment_core_4cue` v `sky_photo.py`):**
  - Kadar je mediana svetlosti neba v zenitu `L* < 38`, algoritem samodejno preklopi na nočne uteži (močnejša utež lokalni teksturi/gradientu, zavračanje toplih uličnih svetilk/osvetljenih oken in strožja robna pregrada `grad > 4,2 | lstd > 3,8`), da temne neosvetljene stavbe in drevesa ne zdrsnejo v nočno nebo.
- **Prikaz vertikalnega razpona elevacije in namig za nočne / šibko prekrite posnetke (`app.py`):**
  - Napis sestavljene panorame prikazuje točen elevacijski razpon (`Elevacija fotografij: +X° do +Y°`), pod poravnavo pa se pri `NCC < 0,25` ali `is_low_light == True` izpiše kratek terenski namig za fino nastavitev naklona in občutljivosti.

### Izboljšano (`Changed / Improved`)
- **Pogoj `NCC ≥ 0,35` in omejitev `|dy| ≤ 4 %` višine slike (`stitch_multi_sky_photos` v `sky_photo.py`):**
  - Parno vertikalno poravnavo `dy` se uporabi izključno pri zanesljivem ujemanju (`pair_ncc ≥ 0,35`, sicer `dy = 0`), vsi zamiki so centrirani na ničelno povprečje in omejeni na `±4 %` višine slike.
- **Višji privzeti naklon kamere za ultra-širokokotne leče (`compute_default_camera_pitch_deg` v `sky_photo.py`):**
  - Privzeti naklon je nastavljen na `round(vfov_deg * 0,48)` (omejen na `[25°, 52°]`), kar ohrani celotne stavbe nad `0°` tudi pri `0,5×` objektivih.

### Popravljeno (`Fixed`)
- Odpravljeno vertikalno lezenje `dy` pri šumnem nočnem ujemanju (`NCC < 0,25`) in rezanje spodnjega dela stavb pri sestavljanju `0,5×` panoram.

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `app.py`

---

## [2026-12-17] — Popravek naklona kamere pri sestavljanju panoram, resnična pokritost obzorja, CLAHE nočno ujemanje in zaščita 4:3 nočnih posnetkov

### Dodano (`Added`)
- **Samodejni izračun privzetega naklona kamere navzgor (`compute_default_camera_pitch_deg` v `sky_photo.py`) in drsnik `Naklon kamere navzgor [°]` (`app.py`):**
  - Privzeti naklon kamere se samodejno izračuna iz vertikalnega vidnega kota objektiva (`round(vfov_deg * 0,42)`, npr. `~34°–38°` za `0,5×` ultra-širokokotni objektiv in `~22°–26°` za `1×`), tako da horizont `0°` leži pri spodnjem robu fotografije in se stavbe ter drevesa ne odrežejo več.
  - Dodan interaktivni drsnik `Naklon kamere navzgor [°]` (`0°–65°`) za posamezno fotografijo in za večfotografsko sestavljanje v delovnem prostoru `GNSS planiranje`.

### Izboljšano (`Changed / Improved`)
- **Resnična azimutna pokritost in nevtralno šrafiranje nefotografiranih vrzeli (`stitch_multi_sky_photos` v `sky_photo.py`):**
  - `covered_azimuth_deg` in `observed_sector_mask` vedno odražata dejansko pokrite azimute (`covered_az_360`), `svf_pct` in `mean_obstacle_elev_deg` pa se računata izključno na fotografiranih sektorjih (prazne vrzeli se nikoli več ne štejejo kot `0°` odprto nebo).
  - Nefotografirane azimutne vrzeli so na panoramskem in polarnem predogledu jasno označene z nevtralnim temno sivim šrafiranjem namesto zelene barve neba.
- **CLAHE lokalna normalizacija kontrasta za nočno / mrakovo 2D ujemanje (`_photo_2d_structure_descriptor` v `sky_photo.py`):**
  - Pred izračunom Sobel gradientov se uporabi OpenCV CLAHE na svetlosti, okno za izboljšavo EXIF kompasa pa je razširjeno na `±20°`.

### Popravljeno (`Fixed`)
- **Odpravljeno rezanje stavb na dnu sestavljenih panoram** (prej fiksni `pitch_deg = 15°` pri `0,5×` leči je povzročal lažnih `SVF = 99,6 %` in `2,2°` povprečne višine ovir).
- **Odpravljena napačna klasifikacija temnih `4:3` nočnih telefonskih fotografij kot `360° ribje oko (leča navzgor)` (`detect_photo_mode` v `sky_photo.py`):** za `fisheye_upward` se zdaj zahteva skoraj kvadratno razmerje stranic (`0,90–1,12`) in skoraj popolnoma črni vsi 4 vogali (`mean < 12`, `std < 8`).

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `app.py`

---

## [2026-12-17] — Izločitev OSM cest in travnikov ter visokonatančno zaznavanje podeželskih streh v `ortho_ml.py`

### Dodano (`Added`)
- **Trda izločitev OSM cest (`way["highway"]`) (`gnss_plan.py`, `ortho_ml.py`):**
  - `_fetch_osm_obstacles_uncached` in `_parse_overpass_obstacles` v isti poizvedbi Overpass pridobita tudi OSM cestno mrežo (`roads`: `coords_4326`, `highway`), ki jo `rasterize_osm_roads_mask` rasterizira z varnostnim pasom (`2,0 m` poti/steze, `3,2 m` kolovozi, `5,5 m` asfaltne in servisne ceste) ter popolnoma izniči ML in Sentinel-2 zaznave stavb na cestah.
- **Dvojni detektor streh z zahtevo po senci / kontrastu roba (`_detect_dual_roof_candidates` v `ortho_ml.py`):**
  - Detektor A zaznava opečnate/terakota poševne strehe (`a* > 10`, `b* > 8`, `R > G + 14`, `R > B + 20`, `L* ∈ [22, 82]`, `ExG < 0`), Detektor B pa temno sive / pločevinaste / svetlo sive gladke strehe (`S < 0,22`), ki jih obvezno preverja z mejno vrženo senco (`L* < 28`), močnim svetlostnim kontrastom roba (`ΔL* > 14`) ali okrepitvijo razreda pozidanosti ESA WorldCover (`50`).

### Izboljšano (`Changed / Improved`)
- **Strogo zavračanje trave in pokošenih senenih travnikov (`_compute_vegetation_meadow_mask` v `ortho_ml.py`):**
  - Pred detekcijo streh izloči zeleno vegetacijo in rumeno-zelene pokošene travnike (`ExG > 10` ali `(G > R ∧ G > B)` ali `HSV H ∈ [35°, 170°]` pri `S > 0,14`).
- **Omejitev `RandomForest` na območja z ≥ 3 OSM stavbami in strožja geometrija komponent (`detect_orthophoto_buildings_ml`):**
  - In-scene `RandomForestClassifier` se sproži samo pri `≥ 3` OSM stavbah (`prob ≥ 0,62`, negativni vzorci iz cest, travnikov, krošenj in senc); vsaka komponenta mora opraviti filter `cv2.minAreaRect` (`35–1800 m²`, širina `≥ 4,5 m`, razmerje stranic `≤ 3,8`, `solidity ≥ 0,62`, `rectangularity ≥ 0,48`), kar zanesljivo odstrani podolgovate cestne trakove.

### Popravljeno (`Fixed`)
- Odpravljene lažne rdeče/magenta ML zaznave stavb po dolžini asfaltnih cest in po pokošenih travnikih na podeželskih ortofotih ter izboljšan odpoklic nevrisanih podeželskih hiš tudi pri `0` OSM stavbah.

### Prizadeti moduli (`Modules`)
- `ortho_ml.py`, `gnss_plan.py`

---

## [2026-12-17] — Vžig ciljnega objekta v 3D mrežo ovir, izločitev trave v GrabCut, baza `G1–G2 ≥ 25 m`, ohranjen zoom v `Več točk` in prednastavitve 360° leče

### Popravljeno (`Fixed`)
- **Vžig ciljnega objekta v 3D `obs_h_grid` pred SVF in LoS (`_burn_target_object_into_obstacle_grid` v `geodetic_network.py`):**
  - Vsak z ortofotom zaznan ali ročno narisan ciljni objekt (tudi če manjka v OSM) se takoj rasterizira kot trdna stavba (`cls = 2`, `h ≥ 9,0 m` oziroma mediana sosednjih stavb) še pred izračunom SVF, kandidatnih stojišč in 3D LoS, zato vizure nikoli več ne gredo skozi ciljno stavbo in je objekt jasno viden kot rdeča ovira na SVF karti.
- **Odprava prelivanja v travo pri segmentaciji objekta na ortofotu (`geodetic_network.py`):**
  - Kadar uporabnik klikne na ne-vegetacijsko streho (`ExG < 15`), `detect_object_footprint` pred zagonom `cv2.grabCut` označi vse močno zelene piksle trave/dreves (`ExG > 18` in `G > R + 6`) kot zanesljivo ozadje (`cv2.GC_BGD`), kar prepreči prelivanje tlorisa v okoliške travnike.
- **Zanesljiva minimalna baza GNSS datuma `G1–G2 ≥ 25 m` (`geodetic_network.py`):**
  - Izbira para GNSS točk (`best_gnss_pair`) strogo nagrajuje razmik `≥ 25 m` in nasprotni strani objekta (`az_sep ≥ 110°`) ter kaznuje baze `< 25 m`.
- **Ohranjen zoom in središče zemljevida med podnačini `Več točk` (`app.py`):**
  - Podnačini `Dodajaj točke s klikom`, `Nariši območje izmere` in `Avtomatska mreža okoli objekta (Qxx)` zdaj delijo enoten `mp_map_center` in `mp_map_zoom` (privzeto `17`, ob zaznavi objekta `18`), tako da preklapljanje nikoli ne odzoomira ali preskoči pogleda.

### Izboljšano (`Changed / Improved`)
- **Jasne prednastavitve `Kalibracija 360° leče` (`app.py`):**
  - Surov drsnik `170°–210°` je nadomeščen s preglednim izbirnikom prednastavitev (`Standardna dvojna 360° kamera 190°`, `Polkrogelna leča ribje oko 180°`, `Široka dvojna 360° leča 200°`, `Ročno (napredno)`) in pojasnilnim namigom.

### Prizadeti moduli (`Modules`)
- `geodetic_network.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-16] — Kalibracija `>180°` vidnega kota 360° leče, kompenzacija vinjetiranja oblačnih robov in odprava pikic v nebu (`sky_photo.py`, `gnss_plan.py`, `app.py`)

### Izboljšano (`Changed / Improved`)
- **Kalibracija vidnega kota 360° ribjega oka (`fisheye_fov_deg` v `sky_photo.py`, `app.py`):**
  - `reproject_to_polar_skyplot` in `segment_sky_and_obstacles` zdaj preslikata pravi horizont (`el = 0°`) na polmer `r_horizon = R_lens * (180° / fisheye_fov_deg)` (privzeto `190°` za `dual_fisheye_360` in `180°` za enojno `fisheye_upward`), kar natančno odreže pas pod horizontom (prsti/ohišje pri `>180°` 360° kamerah) in odpravi precenjevanje elevacije stavb.
  - Dodan kompakten drsnik **`Vidni kot 360° leče [°]`** (`170°–210°`, korak `5°`) v Delovnem prostoru 4 ob naloženi fotografiji ribjega oka.
- **Kompenzacija radialnega vinjetiranja in glajenje maske neba (`sky_photo.py`):**
  - Pred segmentacijo se na svetlosti `L*` uporabi nežna radialna kompenzacija `1 + 0,18 · (r/R)²`, zato temnejši oblačni robovi blizu horizonta niso več lažno izrezani kot ovire.
  - Verjetnostna mapa se pred pragovanjem rahlo zgladi (`GaussianBlur 5×5`), drobne osamljene pikice sredi neba (`< 0,15 %` površine diska) pa se samodejno zapolnijo (`_fill_small_interior_sky_holes`).
- **2D maska `polar_sky_mask` za viseče ovire (`sky_photo.py`, `gnss_plan.py`):**
  - Viseče ovire (semaforji, drogovi debeline `≤ 12°` z odprtim nebom `≥ 8°` spodaj) v `polar_sky_mask` in izračunu vidnosti satelitov zakrijejo samo svoje dejanske elevacije, ne pa odprtega neba pod njimi.

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `gnss_plan.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-16] — Popravek napake `dual_fisheye_half` pri nalaganju 360° Dual-Fisheye fotografij na Streamlit Cloud

### Popravljeno (`Fixed`)
- **Odpravljena napaka `segment_sky_and_obstacles() got an unexpected keyword argument 'dual_fisheye_half'` (`app.py`, `sky_photo.py`):** `_load_sky_photo_module()` zdaj ob vročem nalaganju (*hot-deploy*) na Streamlit Cloud preveri prisotnost `select_dual_fisheye_sky_half`, parametra `dual_fisheye_half` v podpisu `segment_sky_and_obstacles(...)` ter čas spremembe datoteke (`mtime`) in samodejno znova naloži `sky_photo`, tako da zastarel modul v `sys.modules` nikoli več ne povzroči napake.

### Prizadeti moduli (`Modules`)
- `app.py`, `sky_photo.py`, `CHANGELOG.md`

---

## [2026-12-16] — Samodejna zaznava 360° dvojnega ribjega oka (Dual-Fisheye), prikaz mreže in vizur na karti posamezne točke ter okrepljena ML zaznava podeželskih streh in 360° obroča

### Dodano (`Added`)
- **Samodejna zaznava surovih 360° posnetkov z dvojnim ribjim okom (`dual_fisheye_360` v `sky_photo.py`, `app.py`):**
  - `detect_photo_mode` pred 2:1 panoramo samodejno prepozna 2:1 posnetke z dvema krožnima lečama in črnimi robnimi koti (npr. Ricoh Theta, Insta360, Gear 360).
  - `select_dual_fisheye_sky_half` s kombinacijo svetlosti `L*`, gladkosti gradientov in barvne nevtralnosti (deluje tako v jasnem kot v oblačnem vremenu) samodejno izbere stran leče, usmerjeno proti nebu (`left` ali `right`), jo izreže in obdela z natančno projekcijo `fisheye_upward`.
  - V UI je dodana možnost **`360° dvojno ribje oko (Dual-Fisheye)`** ter 3-stopenjski preklopnik **`Stran leče proti nebu`** (`Samodejno`, `Leva polovica`, `Desna polovica`) in statusna značka izbrane polovice.
- **Kontekst celotne mreže na karti posamezne točke (`app.py`):**
  - V `Avtomatska mreža okoli objekta (Qxx)` (in v standardnem načinu `Več točk` → `Posamezna točka`) se na animirani karti posamezne točke zdaj v preklopnem sloju **`🔗 Mreža točk in vizure`** (`show=True` privzeto) vedno izrišejo tudi ostale točke mreže (`G1, G2, M3..Mn`), tloris ciljnega objekta in 3D tahimetrične vizure (`LoS`).

### Izboljšano (`Changed / Improved`)
- **Zanesljivejša zaznava nemapiranih podeželskih hiš (`ortho_ml.py`, `geodetic_network.py`):**
  - `detect_orthophoto_buildings_ml` zdaj kombinira samonadzorovani `RandomForest` (prag `0,42`) z namenskim detektorjem opečnatih/terakota in kompaktnih sivih streh (`CIE Lab + RGB + gladkost + zavrnitev ozkih cest prek minAreaRect`), tako da rdeče in sive podeželske hiše niso več spregledane niti kadar ima OSM v okolici le eno sivo stavbo.
- **Močnejše 360° obkrožanje objekta v `optimize_network_around_object` (`geodetic_network.py`):**
  - Povišane uteži 2-vizurne pokritosti oglišč/fasad (`9,0×`), 360° obkrožanja (`5,5×`) in kazni za prazne kotne sektorje (`16,0×`) ter zasidranje zamenjav Faze 2 znotraj lastnega sektorja (`85 %`), kar prepreči kopičenje točk le na eni strani objekta.

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `ortho_ml.py`, `geodetic_network.py`, `app.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-16] — Strojno učenje (ML) na ortofotu `0,25 m` za zaznavo dodatnih stavb in dreves + časovna posodobitev s Sentinel-2 (`ortho_ml.py`)

### Dodano (`Added`)
- **Nov lahek ML modul `ortho_ml.py` (NumPy + OpenCV + `scikit-learn` RandomForest, varno znotraj 1 GB RAM brez PyTorch/TensorFlow):**
  - **`fetch_orthophoto_patch`:** samodejno zajame `512 × 512` RGB izrez (`±220 m`) iz uradnega **GURS DOF 0,25 m WMS** (v Sloveniji) ali globalno iz **Esri World Imagery** (`EPSG:3857`), predpomnjen v `@st.cache_data(max_entries=2, ttl=900)`.
  - **`detect_orthophoto_trees`:** na visoki ločljivosti združuje vegetacijska indeksa `ExG` in `VARI` z lokalno teksturo in notranjim samozasenčenjem krošenj (`7×7` kontrast), s čimer zanesljivo loči 3D krošnje dreves od ravnih travnikov.
  - **`detect_orthophoto_buildings_ml`:** samonadzorovano učenje v prizoru (*in-scene self-supervised learning*) — iz 12 značilnosti (`RGB`, `CIE Lab`, `HSV`, `ExG`, `Sobel`, lokalna `5×5` varianca) in znanih lokalnih streh OSM nauči lahek `RandomForestClassifier(n_estimators=25, max_depth=8)` (ali barvno/geometrijsko hevristiko, če OSM stavb ni) ter z morfološkim filtriranjem površine (`20–5000 m²`) in kompaktnosti (`solidity ≥ 0,55`) zazna **nemapirane stavbe** (`ml_new_buildings_mask`).
  - **`apply_sentinel2_change_updates`:** uskladi model ovir z najnovejšim brezoblačnim **Sentinel-2 (10 m)** — posekana drevesa (`NDVI < 0,26`, `ΔNDVI < -0,22`) izniči (`tree_h = 0`), novogradnje (`ΔNDVI < -0,22`, `ΔNDBI > 0,12`, `NDBI > 0,02`) pa doda kot nove ovire (`8,5 m`).
- **Integracija v 3D model ovir in UI (`gnss_plan.py`, `app.py`, `i18n.py`, `requirements.txt`):**
  - Nova kljukica **`🧠 ML zaznava dodatnih stavb in dreves iz ortofota (0,25 m) + posodobitev s Sentinel-2`** v `Nastavitve modela ovir` (privzeto vklopljena).
  - Nov preklopni sloj **`🧠 ML zaznane stavbe (ortofoto) & S2 spremembe`** v `LayerControl` (`show=False` privzeto; magenta = ML nemapirane stavbe, jantarna = S2 novogradnje, cijan = S2 poseki) ter 1-vrstični povzetek zaznanih sprememb pod zemljevidom.

### Prizadeti moduli (`Modules`)
- `ortho_ml.py` (nov), `gnss_plan.py`, `app.py`, `i18n.py`, `requirements.txt`, `README.md`, `CHANGELOG.md`

---

## [2026-12-16] — Odprava sivega zemljevida in manjkajočega `LayerControl` v `Avtomatska mreža okoli objekta (Qxx)` ter enotna privzeta elevacijska maska `10°`

### Popravljeno (`Fixed`)
- **Zanesljiva podlaga in vedno viden `LayerControl` v `Avtomatska mreža okoli objekta (Qxx)` (`app.py`):**
  - Tako na zemljevidu za izbor objekta (`m_obj`) kot na zemljevidu rezultatov optimizirane mreže (`m_net`) je zdaj z `_add_standard_basemaps(..., active_key="satellite")` privzeta vidna podlaga vedno **`Satelitska podlaga (Esri)`** (`show=True`), medtem ko so **`🇸🇮 Ortofoto GURS (0,25 m)`**, **`Topografska karta`** in **`OpenStreetMap`** na voljo za preklop v `LayerControl` (`position="topright", collapsed=True`). Tako zemljevid na Streamlit Cloud in tablici nikoli več ne ostane prazen siv ob izpadu/zakasnitvi GURS WMS strežnika.
  - Na zemljevidu izbora objekta (`m_obj`) je `width=None` nadomeščen z `use_container_width=True`, da je gumb `LayerControl` zgoraj desno vedno viden in dostopen tudi na ožjih zaslonih.

### Izboljšano (`Changed / Improved`)
- **Enotna privzeta elevacijska maska (`Kot odseka / Cutoff`) nastavljena na `10°` povsod (prej `15°`):**
  - Posodobljeni privzeti parametri drsnikov in funkcij v načinih `Ena točka`, `Več točk / Območje izmere`, `Avtomatska mreža okoli objekta (Qxx)`, Zavihek 4 (`Validacija z RINEX meritvami`), `AI pomočnik` in `Geodetski elaborat` (`app.py`, `gnss_plan.py`, `geodetic_network.py`, `report_generator.py`, `ai_pomocnik.py`).

### Prizadeti moduli (`Modules`)
- `app.py`, `gnss_plan.py`, `geodetic_network.py`, `report_generator.py`, `ai_pomocnik.py`, `CHANGELOG.md`

---

## [2026-12-16] — Odprava zatikanja zemljevida pri RINEX validaciji, lokalni drsnik `Cutoff` v Zavihku 4 in 1-klik generator `Geodetski elaborat`

### Dodano (`Added`)
- **Nov modul `report_generator.py` — 1-klik generator geodetskega elaborata (`📄 Geodetski elaborat`):**
  - Generira samostojen, za tisk A4/PDF oblikovan **HTML elaborat** (`@page` / `@media print` CSS + vgrajeni vektorski **SVG Polar Skyplot** in **SVG graf števila satelitov in PDOP** za RINEX sejo) ter čist **Markdown povzetek (`.md`)** brez težkih odvisnosti (samo Python stdlib + NumPy).
  - Podpira tako **celoten GNSS + 3D model ovir + 360° fotografija + RINEX validacija elaborat** (`build_geodetic_elaborat_html` / `build_geodetic_elaborat_md` v Zavihku 3 in Zavihku 4) kot **Qxx elaborat geodetske mreže okoli objekta** (`build_network_elaborat_html` / `build_network_elaborat_md` v `Avtomatska mreža okoli objekta`).
  - Vključuje samodejni strokovni geodetski zaključek z analizo točnosti, PDOP in azimutnih odstopanj (vključno z oceno povprečnega roba FN pri elevaciji ovir).
- **Lokalni drsnik `Kot odseka za RINEX primerjavo (Cutoff) [°]` (`0°–45°`) neposredno v Zavihku 4 (`app.py`):**
  - Prikazuje zaznano najnižjo elevacijo v RINEX datoteki (`Min. elevacija v RINEX: X,X°`) in ob premiku drsnika ali preklopu filtrov v `< 0,2 s` v živo ponovno izračuna validacijski Skyplot, Ganttov diagram, KPI kartice in tabele iz predpomnjenih vhodov (`ws5_rinex_val_inputs_cache`) brez ponovnega branja RINEX ali prenosa SP3 orbit.

### Izboljšano (`Changed / Improved`)
- **Odprava zatikanja zemljevida pri velikih (50+ MB) RINEX datotekah (`app.py`):**
  - Razčlenjena vsebina RINEX se predpomni po podpisu `(ime_datoteke, velikost)` v `st.session_state["rinex_parsed_cache"]`, zato se `rnx_file.getvalue()` in `parse_rinex_obs(...)` nikoli več ne ponavljata ob klikih na zemljevid, premiku drsnikov ali preklopu zavihkov.
  - Vgrajeni 3D zemljevid ovir v Zavihku 4 se izrisuje prek statičnega `components.html(m_rnx._repr_html_(), height=420)` brez dvosmernih Streamlit rerun dogodkov (`st_folium`).

### Prizadeti moduli (`Modules`)
- `report_generator.py` (nov), `app.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-15] — 360° sklenjen obroč okoli vseh strani objekta, stroga izločitev sosednjih streh (`≥ 2,5 m`) in pravi 3D SVF sloj v zavihkih po točkah

### Dodano (`Added`)
- **360° sektorska postavitev in sklenjen obroč okoli vseh fasad (`optimize_network_around_object` v `geodetic_network.py`, `app.py`):**
  - Prostor `[0°, 360°)` okoli težišča objekta se razdeli na $N$ enakih kotnih sektorjev (poravnanih na glavno os objekta), kar prepreči kopičenje točk le na eni strani stavbe.
  - Optimizator strogo kaznuje velike kotne vrzeli (`> 360°/N + 35°`), nagrajuje neposredno optično vidnost med zaporednimi točkami obroča (`S_0 – S_1 – … – S_{N-1} – S_0`), preverja 2-vizurno pokritost vseh oglišč in sredin daljših fasad (`> 10 m`) ter v 5. KPI kartici poroča **`✅ Sklenjen 360° obroč`** in **`Obroč XX %`**.
- **Stroga izločitev sosednjih streh z varnostnim pasom `≥ 2,5 m` (`build_candidate_pool` v `geodetic_network.py`):** morfološko razširjena maska vseh trdnih stavb (`cv2.dilate`) zagotavlja, da nobeno predlagano stojišče nikoli ne pristane na strehi sosednje stavbe.

### Popravljeno (`Fixed`)
- **Odpravljen prazen cian kvadrat `100.0 % (offline rezerva)` v zavihku 1 posamezne točke (`gnss_plan.py`, `geodetic_network.py`):** `prebuilt_grid` v `analyze_multipoint_gnss_and_los` in `compute_network_per_station_gnss` zdaj zanesljivo prenaša dejansko izračunano 3D mrežo `svf_pct_grid`, `open_sky_overlay_uri` in pravi vir modela ovir (`GURS LiDAR` / `OSM + Meta/WRI 1 m + DEM`) v `per_point_results` vseh točk (`G1, G2, M3..Mn`).

### Prizadeti moduli (`Modules`)
- `geodetic_network.py`, `gnss_plan.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-15] — Preglednejše elipse pogreškov s prilagodljivim merilom in SVF masko ovir, močnejša geometrija mreže, takojšnja ponovna izravnava $Q_{xx}$ in polna 4-zavihkova GNSS analiza

### Dodano (`Added`)
- **Prilagodljivo merilo elips pogreškov in preklopna maska ovir SVF (`app.py`, `geodetic_network.py`):** neposredno nad rezultatsko karto mreže so dodani drsnik **`Merilo elips pogreškov [×]`** (`100–1000×`, samodejni privzeti prikaz ~`250×` brez prekrivanja celotne soseske), stikalo **`Prikaži masko ovir (SVF)`**, drsnik **`Prosojnost maske ovir [%]`** ter pregledna enovrstična legenda simbolov pod karto.
- **Urejanje koordinat s takojšnjo ponovno izravnavo $Q_{xx}$ in seznam vizur (`re_adjust_network_from_edited_stations` v `geodetic_network.py`, `app.py`):** tabela točk mreže zdaj omogoča neposreden popravek koordinat `D96/TM E [m]` in `N [m]` (`st.data_editor`) ter takojšen preračun 3D LoS, $Q_{xx}$ elips in GNSS v `< 0,5 s` (**`🔄 Ponovno izravnaj Qxx`**), dodan pa je tudi razširljivi **`📐 Seznam vizur v mreži (poligonske stranice)`** z dolžino, geodetskim azimutom in optično vidnostjo.
- **Neposredna 4-zavihkova GNSS analiza za vse točke optimizirane mreže (`compute_network_per_station_gnss` v `geodetic_network.py`, `app.py`):** ob optimizaciji mreže se na že zgrajeni 3D mreži ovir samodejno preračunajo `24h povp. PDOP`, `Vidni sat.` in `Ocena GNSS [0–100]` za vsako točko (`G1, G2, M3..Mn`), spodaj pa so takoj na voljo vsi 4 zavihki (karta ovir in satelitov, animirani Skyplot s 360° masko ovir, 24-urni DOP grafi ter prenos uradnih GNSS produktov).

### Izboljšano (`Changed / Improved`)
- **Kompaktnejša in močnejša geometrija optimizirane mreže (`optimize_network_around_object` v `geodetic_network.py`):** optimizator prednostno izbira stojišča v obroču `12–75 m` okoli objekta z minimalnim razmakom `≥ 18 m`, `3×` močneje nagrajuje proste vizure (`Vidno`) pred krošnjami, spodbuja višjo nadštevilnost (`f ≥ 6`, diagonalne povezave) in uporablja sklenjeno analitično formulo azimuta elipse $\theta = \frac{1}{2}\operatorname{atan2}(2q_{EN}, q_{NN}-q_{EE})$.
- **Čistejši vmesnik načina `Avtomatska mreža okoli objekta (Qxx)` (`app.py`):** ročna orodna vrstica (*Naloži primer 4 točk*, *Dodaj točko*, *Počisti točke*) je v tem načinu skrita, predogled zaznanega tlorisa na ortofotu pa je prikazan v kompaktni `220 px` kartici ob povzetku površine in oglišč.

### Popravljeno (`Fixed`)
- Odpravljen klic `compute_open_sky_suitability_grid` v `geodetic_network.py` z ustreznimi poimenovanimi parametri, tako da je podlaga **Maska ovir / Odprto nebo (SVF)** zanesljivo na voljo tudi na rezultatski karti optimizirane mreže.

### Prizadeti moduli (`Modules`)
- `geodetic_network.py`, `app.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-15] — Avtomatska zasnova geodetske mreže okoli objekta (OSM / GURS DOF 0,25 m GrabCut) in 2D izravnava po metodi najmanjših kvadratov ($Q_{xx}$)

### Dodano (`Added`)
- **Nov modul [`geodetic_network.py`](geodetic_network.py) za avtomatsko zasnovo in $Q_{xx}$ optimizacijo geodetskih mrež okoli objekta:**
  - **Hibridna zaznava tlorisa objekta (`detect_object_footprint`):** 1-klik zaznava ciljnega objekta na ortofotu: najprej preveri točen vektorski tloris **OSM**, pri novih ali neevidentiranih objektih (novogradnje, mostovi, trgi) pa samodejno prenese izrez `512 × 512` iz **GURS DOF 0,25 m WMS** (v Sloveniji) oz. **Esri World Imagery** (globalno) ter tloris segmentira s pomočjo `cv2.grabCut` + LAB barvnega semena in poenostavitve `cv2.approxPolyDP` (podprto je tudi ročno risanje poligona).
  - **Bazen primernih stojišč (`build_candidate_pool`):** samodejno izloči območje objekta z varnostnim odmikom (`3–20 m`), druge stavbe, vodne površine in strma pobočja (`> 28°`) ter predizračuna lokalni GNSS `SVF [%]` in 3-stopenjsko 3D tahimetrično vidnost (`clear` / `under_canopy` / `blocked`) do vseh oglišč objekta in med kandidatkimi točkami.
  - **2D Gauss-Markovova izravnava hibridne GNSS + tahimetrične mreže (`adjust_geodetic_network_qxx`):** sestavi matriko načrta $A$ in uteži $P$ za tahimetrične dolžine ($\sigma_d = \sigma_{d0} + \text{ppm} \cdot d$), obojestranske horizontalne smeri ($\sigma_\alpha = 1'' / 3'' / 5''$, orientacijske neznanke $z_i$) ter utežene GNSS datum opazovanja na odprtih stojiščih (`G1`, `G2`), izračuna kofaktorsko matriko $Q_{xx} = (A^T P A)^{-1}$, elipse pogreškov ($a, b, \theta$ za $1\sigma$ in $95\%$), položajni pogrešek $m_p = \sqrt{q_{EE} + q_{NN}}$ [mm] ter prostostne stopnje $f = n - u$.
  - **Optimizator geometrije mreže (`optimize_network_around_object`):** dvostopenjska optimizacija (požrešna začetna postavitev + iterativna izmenjava točk / simulirano ohlajanje), ki zagotavlja sklenjeno mrežo, maksimizira pokritost oglišč objekta z $\ge 2$ vizurama (ugoden kot preseka `30°–150°`) in minimizira $\max(m_p)$ in $\overline{m_p}$.
- **Nov način **`🏗️ Avtomatska mreža okoli objekta (Qxx)`** v Delovnem prostoru 4 (`GNSS planiranje` → `Več točk`, `app.py`):**
  - Interaktivni 2-koračni vmesnik z aktivno podlago **Ortofoto GURS (0,25 m)**, prikazom zaznanega tlorisa v svetlo modri barvi + verifikacijske sličice, nastavitvijo števila točk (`4–10`), radija iskanja (`50–250 m`), minimalnega odmika (`3–20 m`) in natančnosti tahimetra (`1" / 3" / 5"`).
  - Rezultatski zemljevid s pravimi rotiranimi **95 % elipsami pogreškov** v preglednem merilu (`250×–1500×`), vizurami mreže in opcijskim slojem vizur na oglišča objekta, pregledna tabela izravnave, 1-klik prenos točk (`G1, G2, M3..Mn`) v standardno večtočkovno GNSS analizo, izvoz `.csv`/`.json` ter neposredna geodetska ocena v AI Pomočniku.

### Izboljšano (`Changed / Improved`)
- Dodan lahek paket `opencv-python-headless>=4.9.0` v `requirements.txt` (brez težkih odvisnosti PyTorch/TensorFlow, popolnoma varno za Streamlit Cloud 1 GB RAM) ter dopolnjena dokumentacija v `README.md`.

### Prizadeti moduli (`Modules`)
- `geodetic_network.py`, `app.py`, `requirements.txt`, `README.md`, `CHANGELOG.md`

---

## [2026-12-14] — 4-konstelacijske MGEX SP3 orbite za BeiDou, filtriranje RINEX validacije po kotu odseka, zaznava izklopljenih satelitov (`E14/E18`) in sinhronizacija lokacije RINEX z zavihki 1–3

### Dodano (`Added`)
- **4-konstelacijske MGEX SP3 orbite za BeiDou (`_fetch_sp3_for_dates` v `rinex_validation.py`):** kadar RINEX opazovalna datoteka vsebuje satelite **BeiDou (`C`)**, sistem prednostno prenese 4-konstelacijske MGEX precizne orbite (`GFZ0MGXRAP`, `COD0MGXFIN`, `WUM0MGXFIN`, `WUM0MGXRAP`, `GBM0MGXRAP`) prek SOPAC/GSSC/BKG, da so v validaciji polno zajeti vsi 4 sistemi (`G`, `R`, `E`, `C`). Če katera konstelacija v SP3 kljub temu manjka, se v tabeli prikaže jasna oznaka `Ni v SP3` namesto zavajajočih ničel.
- **Filtriranje RINEX validacije po kotu odseka (`filter_below_cutoff=True` v `rinex_validation.py`, `app.py`):** novo privzeto vklopljeno stikalo **`Primerjaj samo nad izbranim kotom odseka (Cutoff: XX°)`** prepreči, da bi se sateliti, ki jih sprejemnik sledi pod izbranim kotom odseka, lažno šteli kot `FN` (*Dodatni v RINEX*), ob tem pa se izpiše tudi dejanska zaznana minimalna elevacija v RINEX (`Min. elevacija v RINEX: X.X°`).
- **Samodejna zaznava izklopljenih / nezdravih satelitov pri visoki elevaciji (`exclude_unhealthy_prns=True` v `rinex_validation.py`, `app.py`):** sateliti brez enega samega opazovanja v RINEX kljub visoki elevaciji (`≥ 45°` vsaj `15 min`, npr. Galileo `E14` / `E18`) so samodejno označeni kot `⚠️ Izklopljen v sprejemniku (0 min pri >45°)` in privzeto izključeni iz statistike ovir (`TP`/`FP`), da ne popačijo točnosti 3D modela ovir.
- **Sinhronizacija lokacije RINEX in vgrajen 3D zemljevid ovir v zavihku 4 (`app.py`):** ob zagonu validacije z vključeno možnostjo *Uporabi lokacijo in čas iz RINEX datoteke* se koordinate RINEX samodejno prenesejo na glavni zemljevid (`gnss_sta_lat`, `gnss_sta_lon`, zoom `17`), v zavihek 4 se vgradi interaktivna Leaflet karta 3D modela ovir (*Open-Sky SVF* + `Ortofoto GURS 0,25 m` / `Esri`), hkrati pa se takoj napolnijo tudi zavihki 1–3 (*Satelitska karta*, *Animirani Skyplot*, *DOP grafi*) brez ponovnega izračuna.

### Izboljšano (`Changed / Improved`)
- **Preglednost zavihka 4 (`app.py`):** tabeli *Podrobna tabela po satelitih (PRN)* in *Odstopanja po azimutnih sektorjih* sta zdaj zloženi ena pod drugo v polni širini (brez stisnjenega vodoravnega pomikanja), Ganttov grafikon samodejno prilagaja višino številu satelitov (`max(460, 22 * n + 90)`), 5. KPI kartica pa uporablja jedrnat naziv 3D modela ovir brez krajšanja besedila (`GURS LiDAR 2 m`, `OSM + Meta 1 m + DEM`, `Foto + 3D model`).

### Popravljeno (`Fixed`)
- Odpravljen izpad konstelacije **BeiDou (`0 / 0 / 0`)** pri uporabi operativnih 3-konstelacijskih datotek `COD0OPSFIN` ter napihovanje `FN` zaradi neskladja med sprejemnikovim in simulacijskim kotom odseka.

### Prizadeti moduli (`Modules`)
- `rinex_validation.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-14] — 3-stopenjska tahimetrična vidnost (pod krošnjami), načrtovalnik GNSS + tahimetrične navezave (`G1 + G2 + P1`) in popravek risanja poligona

### Dodano (`Added`)
- **Samodejni načrtovalnik GNSS + tahimetrične navezave (`plan_gnss_tachymetry_tiein` v `gnss_plan.py`, `app.py`):**
  - V načinu *Več točk* samodejno poišče optimalen par odprtih GNSS stojišč (**`G1`** za tahimeter + **`G2`** za orientacijo na medsebojni bazi `35–250 m` z optično vidnostjo), ki pokrije največ zastiranih ciljnih točk (`T1..Tn`); kadar trdna stavba ali relief blokira vizuro iz `G1`, predlaga še vmesno poligonsko točko **`P1`**.
  - Na `Združeni karti` je dodan preklopni sloj **`🎯 Predlagana GNSS + tahimetrična navezava (G1 + G2)`** z modro orientacijsko bazo `G1 ━━ G2`, zelenimi/oranžnimi vizurami na ciljne točke ter pregleden geodetski povzetek s koordinatami `D96/TM` & `WGS84` in neposrednim prenosom v AI Pomočnika.
- **Vidnostno preverjen odprti ekscenter v načinu *Ena točka* (`compute_open_sky_suitability_grid` v `gnss_plan.py`):** predlagana odprta točka (`SVF ≥ 75 %`) zdaj upošteva 3-stopenjsko optično vidnost nazaj na ciljno stojišče (`🟢 Prosta vizura` > `🟡 Pod krošnjami` > `🔴 Zakrito`).

### Izboljšano (`Changed / Improved`)
- **3-stopenjska realistična 3D tahimetrična vidnost (`compute_3d_tachymetry_los` v `gnss_plan.py`, `app.py`):** loči trdne ovire (`stavba` / `relief` → **🔴 Zakrito**) od drevesnih krošenj (`vegetacija` brez trdnih ovir → **🟡 Pogojno vidno pod krošnjami** s prikazano dolžino krošenj) ter odprtih vizur (**🟢 Vidno**), z ustreznim barvnim slogom na Leaflet karti in v tabeli parov.

### Popravljeno (`Fixed`)
- **Odpravljen ponastavitveni hrošč pri risanju poligona v načinu *Več točk* (`app.py`):** preklopnik `mp_interact_mode` (`Dodajaj točke s klikom` ↔ `Nariši območje izmere`) je trajno vezan na stanje seje (`_mp_interact_mode_persisted`), tako da zaključek narisanega poligona nikoli več ne vrne vmesnika na način klikanja ali izgubi območja; zajeto območje se izriše v turkizni barvi s prikazom površine v hektarjih (`ha`).

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `app.py`, `CHANGELOG.md`, `README.md`

---

## [2026-12-14] — Popravki validacije RINEX (`combined_phys_mask`), ocene stojišča pri visokem SVF, samodejne povečave EXIF in zenitnega prelivanja panorame

### Dodano (`Added`)
- **Gumb za 1-klik brisanje vseh fotografij (`🗑️ Počisti vse fotografije` v `app.py`):** dinamični ključ nalagalnika (`gnss_photo_uploader_nonce`) omogoča takojšnje brisanje 10+ naloženih fotografij in stožcev z enim klikom.
- **Samodejna povečava zemljevida na EXIF GPS (`app.py`):** ob nalaganju enojne ali več fotografij z EXIF GPS se glavni zemljevid lokacije samodejno premakne in poveča na **zoom 18**, tako da so takoj jasno vidni stojišče in orientacijski stožci (`#1`, `#2`, …).

### Izboljšano (`Changed / Improved`)
- **Gladko radialno zenitno prelivanje in močnejše čiščenje šivnih špic (`sky_photo.py`):** v `stitch_multi_sky_photos` je oster enobarvni zenitni krog zamenjan z radialnim kosinusnim prelivom od dejanske zgornje barve neba po azimutu proti zenitu (+ 10 px vertikalno prelivanje), ozke navpične šivne stolpce pa odstrani kombinacija `_remove_narrow_horizon_spikes` (`≤ 9°`) in krožnega 1D morfološkega odpiranja (`7°`).
- **Čistejši vmesnik (`app.py`):** odstranjena podvojena oznaka nalagalnika RINEX v Zavihku 4 ter skrito polje `Zrcali V/Z (leča navzgor)` pri običajnih telefonskih fotografijah.

### Popravljeno (`Fixed`)
- **Odpravljena napaka `KeyError: 'combined_phys_mask'` v validaciji RINEX (`gnss_plan.py`, `app.py`):** `run_gnss_mission_plan` zdaj neposredno vrača `combined_phys_mask` / `combined_phys_mask_deg`, Zavihek 4 pa uporablja varni večstopenjski fallback (`_extract_sim_horizon`) brez možnosti `KeyError`.
- **Pravilna ocena stojišča (`85–98/100`) in nizka večpotnost pri visokem `SVF` v foto/združenem načinu (`gnss_plan.py`):** kadar sta aktivna način *Samo fotografija* ali *Združeno (prednost fotografiji)*, se za oceno stojišča in tveganje večpotnosti uporabita dejanski aktivni `SVF` in `PDOP` (namesto povoženega grobega satelitskega `station_svf_pct` in bližinskih penalov); pri `SVF ≥ 82 %` in `PDOP ≤ 2,0` se pravilno priporoči **RTK / hitra statika** z nizkim tveganjem večpotnosti.

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `sky_photo.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-14] — Empirična validacija napovedi GNSS proti dejanskim meritvam RINEX (`rinex_validation.py`, Zavihek 4 v Delovnem okolju 4)

### Dodano (`Added`)
- **Nov modul [`rinex_validation.py`](rinex_validation.py) za validacijo RINEX 2/3/4 proti napovedi GNSS:**
  - Pretočni razčlenjevalnik opazovalnih datotek **RINEX 2.xx / 3.xx / 4.xx** (`parse_rinex_obs`) s samodejnim razpakiranjem `.gz`/`.zip`, pretvorbo `APPROX POSITION XYZ` → `WGS84` in `D96/TM`, branjem `SNR (C/N0)` po konstelacijah (`GPS`, `GLONASS`, `Galileo`, `BeiDou`), prijaznim zaznavanjem stisnjenega Hatanaka formata (`.crx`) in samodejnim redčenjem visokofrekvenčnih (1 Hz) datotek do `360` epoh.
  - Samodejni prenos uradnih zgodovinskih **preciznih SP3 orbit** (`CODE`/`GFZ`/`ESOC` preko `gnss_ephemerides.py`) z **9. stopnjo Lagrangeove interpolacije** (`interpolate_sp3_lagrange`) ter samodejnim nadomestnim preklopom na **SGP4 CelesTrak TLE** (`compute_orbits_for_rinex_epochs`).
  - Celovit validacijski motor (`compare_prediction_with_rinex`), ki izračuna matriko zmede (**TP / TN / FP / FN**), točnost, natančnost, priklic in **F1** skupno in po konstelacijah, **RMSE/MAE/pristranskost** števila satelitov, primerjavo napovedanega in dejanskega **RINEX PDOP**, tabelo po satelitih (`PRN`) ter 8-sektorski azimutni profil odstopanj (`N..NW`).
- **Nov Zavihek 4 v Delovnem okolju 4 (`📡 Validacija z RINEX meritvami` v `app.py`, `i18n.py`):**
  - Postavljen med *DOP grafi* (Zavihek 3) in *Prenos GNSS produktov* (zdaj Zavihek 5), deluje takoj samostojno ali z že izračunano simulacijo ter samodejno zgradi 3D model ovir (`GURS LiDAR / OSM + Meta/WRI 1 m + Sentinel-2 + DEM`) in vključi naloženo 360°/terensko fotografijo neba na točni lokaciji iz RINEX glave.
  - Interaktivni 4-barvni **Validacijski polarni Skyplot** (`🟢 TP`, `🔵 FN`, `🟠 FP`, `⬛ TN`), **Ganttova časovna matrika vidnosti po PRN**, dvodelni graf **Število satelitov & PDOP skozi čas**, izvoz `.csv`/`.json` ter gumb **`🤖 Vprašaj AI Pomočnika o rezultatih RINEX validacije`**.

### Prizadeti moduli (`Modules`)
- `rinex_validation.py`, `app.py`, `i18n.py`, `CHANGELOG.md`, `README.md`

---

## [2026-12-14] — Orientacijski stožci fotografij na zemljevidu, ultra-širokokotni EXIF FOV (0,5×), popravki krošenj Meta/WRI in prednost terenski fotografiji

### Dodano (`Added`)
- **Prikaz orientacije fotografij na zemljevidu lokacije GNSS (`_build_photo_orientations_fg` v `app.py`):** v Delovnem okolju 4 na glavnem zemljevidu lokacije izriše polprosojne vidne stožce (FOV), smerne puščice in oštevilčene oznake (`#1`, `#2`, …) z opisom datoteke, azimuta in vidnega kota v preklopnem sloju `📷 Orientacija fotografij`.
- **Urejevalnik azimuta posameznih posnetkov (`app.py`, `sky_photo.py`):** zložljiva tabela `🧭 Orientacija posameznih posnetkov (ročni popravek azimuta)` omogoča ročno fino nastavitev azimuta (`0–359°`) ali izključitev posamezne fotografije s takojšnjo posodobitvijo stožcev na karti in sestavljene 360° panorame.
- **Podpora za ultra-širokokotne (0,5×) in širokokotne (1×) objektive (`compute_fov_from_focal_35mm`, `LENS_PRESETS` v `sky_photo.py`, `app.py`):** samodejno branje `FocalLengthIn35mmFilm` / `FocalLength` iz EXIF ter izračun rektilinearnega `HFOV`/`VFOV` (upoštevajoč pokončno/ležečo orientacijo), skupaj z izbirnikom objektiva (`Samodejno iz EXIF`, `0,5× ~14 mm`, `1× ~26 mm`, `Ročni FOV`).
- **Rektilinearno-valjna projekcija in odprava navpičnih šivnih špic (`_remove_narrow_horizon_spikes`, `_equalize_upper_sky_brightness` v `sky_photo.py`):** pravilna projekcija širokokotnih posnetkov brez ukrivljanja robov, izenačevanje svetlosti zgornjega neba in morfološko glajenje ozkih (`≤ 6°`) navpičnih artefaktov šivov na 360° horizontu.

### Izboljšano (`Changed / Improved`)
- **Prednost terenski fotografiji v združenem načinu (`fuse_and_compare_horizons` v `sky_photo.py`, `run_gnss_mission_plan` v `gnss_plan.py`):** v načinu *Združeno* je privzeto pravilo `Prednost terenski fotografiji (in-situ)` (`photo_priority`), ki v vseh fotografiranih azimutih zaupa dejanski terenski fotografiji (ob ohranjanju daljnega reliefa DEM), z opcijskim preklopom na konzervativni maksimum `max(foto, 3D model)`.

### Popravljeno (`Fixed`)
- **Lažna visoka drevesa na odprtih travnikih in parkih (`gee_engine.py`, `gnss_plan.py`):** agregacija **Meta/WRI Global Canopy Height (1 m → 5 m)** zdaj uporablja 75. percentil (`ee.Reducer.percentile([75])`) namesto `max` z višjim pragom šuma (`< 2,5 m → 0 m`), ko pa je Meta/WRI 1 m aktiven, avtoritativno nadomesti grobi razred dreves `ESA WorldCover 10 m` (namesto `np.maximum`), ter omili robne artefakte vegetacije znotraj `≤ 6 m` od stojišča.

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `gee_engine.py`, `gnss_plan.py`, `app.py`, `CHANGELOG.md`, `README.md`

---

## [2026-12-14] — Popravek uvoza `average_exif_locations` in nadgradnja 2D vizualnega sestavljanja 360° panoram (`sky_photo.py`, `app.py`)

### Dodano (`Added`)
- **2D vizualno ujemanje prekrivanja z navpično poravnavo naklona (`_photo_2d_structure_descriptor`, `_match_2d_overlap`, `_refine_2d_overlap_fine` v `sky_photo.py`):** uporablja normalizirano 2D strukturo (svetlost + Sobel `(gx, gy)` robovi), ki zanesljivo zaklene strehe, stavbe in drevesa v vodoravni (`10–75 %` prekrivanja) in navpični smeri (`±12 %` višine kadra).
- **Samodejna rekonstrukcija vrstnega reda (`_reconstruct_chain_from_pairwise`):** samodejno uredi fotografije od leve proti desni tudi ob obrnjenem (npr. `IMG_7348 .. IMG_7339`) ali naključnem vrstnem redu nalaganja, ter natančno obravnava tako polne 360° obroče (z enakomerno porazdelitvijo napake zaprtja) kot delne loke (`< 310°` z resničnim `observed_sector_mask`).
- **Izenačevanje osvetlitve in gladko kosinusno prelivanje (`_compute_exposure_gains`):** odpravi skoke svetlosti neba in ostre navpične šive med zaporednimi fotografijami ter poroča podrobno diagnostiko (`matched_pairs`, `mean_overlap_pct`, `mean_match_score`, `covered_azimuth_deg`).

### Izboljšano (`Changed / Improved`)
- **Nizkopomnilniško pretočno nalaganje (`stitch_multi_sky_photos`):** vsako veliko fotografijo (10+ MB) prebere in pomanjša eno za drugo (`max_width=420 px`) ter takoj sprosti polno sliko (`gc.collect()`), kar varno deluje znotraj 1 GB RAM omejitve na Streamlit Cloud.

### Popravljeno (`Fixed`)
- **Odpravljena napaka `ImportError: cannot import name 'average_exif_locations'` (`sky_photo.py`, `app.py`):** dodan eksplicitni `__all__` v `sky_photo.py`, varno ponovno nalaganje modula `_load_sky_photo_module()` za vroče posodobitve na Streamlit Cloud ter prijazen `try/except` za poškodovane datoteke v Delovnem okolju 4.

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-13] — Popravek uvoza `format_dop_display` v načinu `Samo fotografija`

### Popravljeno (`Fixed`)
- **Odpravljena napaka `NameError: name 'format_dop_display' is not defined` v zavihku 1 (`📷 Maska ovir in pregled fotografije`) načina `Samo fotografija` (`app.py`):** dodan modulni uvoz `format_dop_display` iz `gnss_plan.py`.

### Prizadeti moduli (`Modules`)
- `app.py`, `CHANGELOG.md`

---

## [2026-12-13] — Večfotografsko 360° sestavljanje obzorja in samodejno povprečenje EXIF GPS koordinat (`sky_photo.py`, `app.py`)

### Dodano (`Added`)
- **Samodejno povprečenje EXIF GPS iz več fotografij (`average_exif_locations` v `sky_photo.py`):** prebere EXIF GPS `(lat, lon, altitude_m)` in azimut kompasa iz vseh naloženih fotografij, izloči grobe osamelce (`> 50 m` od mediane) ter izračuna povprečeno lego stojišča (`mean_lat`, `mean_lon`) in vodoravni raztros (`±X,X m`).
- **Sestavljanje 360° panorame iz prekrivajočih telefonskih fotografij (`stitch_multi_sky_photos` v `sky_photo.py`):**
  - Zmanjša fotografije na delovno širino `≤ 480 px` (`< 30 MB` RAM, `< 1,5 s`), izračuna normalizirane profile navpičnih robov in svetlosti ter poravna prekrivajoče fotografije s kombinacijo EXIF kompasa in fine korelacije (`±12°`) ali zaporedne korelacije prekrivanja (`10–65 %`), z varnim rezervnim načinom enakomerne 360° razporeditve.
  - Mehko zlije prekrivajoče pasove (linearno peresnato prelivanje) na `1440 × 360` zgornjo polkroglo, zapolni zenitno kapo, projicira v ekvivalentni polarni Skyplot (`640 × 640`) ter izvede vsevremensko 360° segmentacijo neba in ovir.
- **Večdatotečno nalaganje v Delovnem okolju 4 (`app.py`):**
  - `accept_multiple_files=True` za nalaganje ene 360°/telefonske fotografije (nespremenjeno delovanje) ali več prekrivajočih fotografij okrog obzorja.
  - Samodejni prenos povprečene EXIF GPS lokacije na GNSS stojišče s pasico (`N/M fotografij, raztros ±X,X m`), prikaz širokega 360° panoramskega predogleda zaznanih ovir + polarnega Skyplota in brezhibna povezava v oba načina (`Samo fotografija` in `Združeno`).

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `app.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-13] — Popravki `sky_photo.py`, točna meja Slovenije za GURS LiDAR, čistejši prikaz za telefon / `Samo fotografija` in razlaga metrik

### Dodano (`Added`)
- **Natančen 50-točkovni mejni poligon Slovenije (`is_inside_slovenia` v `lidar_gurs.py`):** nadomešča grobi pravokotnik; točke v Avstriji (Celovec `46.63, 14.37`, Beljak, Gradec), Italiji (Trst, Gorica), na Hrvaškem (Zagreb) in Madžarskem takoj preskočijo GURS/ARSO/evode LiDAR brez omrežnih klicev ali opozoril in neposredno uporabijo globalni model (`OSM + Meta/WRI 1 m + WorldCover + DEM`).
- **Razlaga metrik primerjave (`app.py`):** pod kazalniki `Primerjava: Terenska fotografija vs. 3D satelitski/LiDAR model` dodana jedrnata razlaga za `SVF fotografija / 3D model`, `Razlika SVF`, `MAE [°]` in `RMSE [°]` (`< 5°` odlično, `5°–12°` dobro, `> 15°` večja lokalna ovira ali zamik severa).

### Izboljšano (`Changed / Improved`)
- **Čist predogled za enojno telefonsko fotografijo (`app.py`):** za `standard_phone` se ne prikazuje več pretežno črn polarni izsek na desni, temveč pregledna kartica (`Odprto nebo v kadru`, `Povprečna višina ovir`, `Azimut pogleda` in opomba za 360° Skyplot).
- **Čist način `Samo fotografija` (`photo_only`) v zavihku 1 (`app.py`):** zavihek 1 (`📷 Maska ovir in pregled fotografije`) ne prikazuje več satelitskega Leaflet zemljevida z orbitami satelitov, temveč samo masko ovir iz fotografije, polarni predogled (za 360°) in ključne GNSS kazalnike z usmeritvijo na zavihek `🧭 Animirani Skyplot`.

### Popravljeno (`Fixed`)
- **Odpravljena napaka `cannot convert float NaN to integer` (`sky_photo.py`, `app.py`):** vse pretvorbe `float -> int`, EXIF azimut (`GPSImgDirection`), prazne maske in ekstremne fotografije (0 % neba, 100 % belega neba, `NaN` EXIF) so varovane s `_safe_finite_float`, `_safe_int` in `np.nan_to_num`.
- **Odpravljene rumene pikice na cesti/tleh (`_clean_phone_sky_mask` v `sky_photo.py`):** odstranjeni nepovezani otočki neba v spodnji polovici telefonskih fotografij, tako da rumena kontura sledi izključno dejanski meji med nebom in ovirami.

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `lidar_gurs.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-13] — Popravki večtočkovnega GNSS planiranja (`Več točk`): enotna ocena stojišča, stabilen zemljevid brez lažnih točk, 1-klik območje za tablico in pregledna baza

### Dodano (`Added`)
- **1-klik ustvarjanje kvadratnega območja za tablico (`app.py`):** v načinu `Nariši območje izmere (poligon)` dodan drsnik `Širina kvadratnega območja [m]` (`100–600 m`, privzeto `250 m`), gumb **`📐 Ustvari kvadratno območje okoli točke`** ter gumb **`🗑️ Počisti narisano območje`** poleg generatorja mreže kandidatk.

### Izboljšano (`Changed / Improved`)
- **Preglednejša združena karta in opcijska skupna baza (`app.py`):** oznaka `⭐ Baza` je prestavljena v svoj izbirni sloj `Predlog skupne GNSS baze (opcijsko)` (`show=False` privzeto v `LayerControl`); v povzetku pod karto se `Opcijska skupna bazna postaja (za RTK bazo / referenčno stojišče)` z oddaljenostjo od najbližje točke prikaže le, če ima vsaj eno stojišče `SVF < 75 %`.

### Popravljeno (`Fixed`)
- **Enotna `Ocena stojišča (0–100)` na vseh mestih (`gnss_plan.py`):** `analyze_multipoint_gnss_and_los` zdaj uporablja izključno enotno funkcijo `recommend_gnss_survey_strategy()` (enako kot način `Ena točka`) za izračun ocene, tveganja večpotnosti in priporočene metode, zato se rangirana tabela, gumbi za izbiro točk (`T1 (XX/100)`), pojavna okna na karti in podrobna kartica stojišča ujemajo 100 % brez odstopanj.
- **Odpravljeno skakanje/odzumiranje zemljevida in podvojene/fantomske točke (`app.py`):** `mp_map_center` in `mp_map_zoom = 16` se inicializirata samo enkrat in se nikoli ne prepišeta ob preklopu načina (`Dodajaj točke` ↔ `Nariši območje`), kliku ali `Počisti točke`; trajna množica `_mp_consumed_clicks` (ki se ne briše ob `Počisti točke`) in varnostni razmik `1,5 m` preprečujeta ponovno dodajanje starih klikov.
- **Čist reset ob `Počisti točke` (`app.py`):** gumb `Počisti točke` zdaj pobriše tudi `mp_drawn_polygon` in `_mp_last_draw_sig`, tako da ne ostaja zastarela pasica `✅ Območje izmere zajeto`.

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-13] — Faza 5 (2. del): Integracija 360° / terenskih fotografij neba v GNSS planiranje (Samo fotografija + Združeno z RMSE/MAE) in AI Pomočnik

### Dodano (`Added`)
- **Plošča za 360° / terenske fotografije neba v Delovnem okolju 4 (`GNSS planiranje` — `app.py`):**
  - Zložljiv razdelek **`📷 360° / terenska fotografija neba (avtomatska maska ovir)`** neposredno nad gumbom za izračun GNSS vidnosti s podporo za `.jpg`, `.jpeg`, `.png`, `.webp`, `.heic`, `.heif` (z ohranjanjem EXIF GPS in kompasa na Android/Samsung napravah).
  - **Samodejna EXIF geolokacija z enkratnim prenosom:** ob nalaganju nove fotografije se aktivno GNSS stojišče samodejno premakne na EXIF GPS koordinate in nastavi `Poravnava severa [°]` iz EXIF kompasa, pri čemer poznejši ročni popravki stojišča na karti ali v poljih koordinat ostanejo nedotaknjeni.
  - **Takojšnji vizualni predogled pred zagonom simulacije:** vzporedni prikaz verifikacijske slike ovir (rdeča = ovire, zelena = nebo, rumena = horizont) in polarne Skyplot projekcije z živimi kazalniki (`SVF foto`, povprečna višina ovir, zaznana vrsta fotografije) ter drsniki za občutljivost (`-1.0` do `+1.0`), poravnavo severa (`0–359°`) in zrcaljenje V/Z.
- **Dva načina GNSS izračuna s fotografijo (`gnss_plan.py`):**
  - **`📷 Samo fotografija (photo_only)`:** preskoči prenose DEM/OSM/LiDAR/Sentinel-2 (`~1–2 s` kjerkoli na svetu) ter izračuna 24-urno vidnost satelitov, DOP in SVF neposredno iz horizonta in 2D polarne maske neba (`polar_sky_mask`, vključno s previsnimi vejami).
  - **`🛰️ Združeno: Fotografija + satelitski 3D model (fused)`:** združi fotogrametrični horizont z 3D modelom ovir (GURS LiDAR / OSM / Meta 1 m / WorldCover / DEM) ter izračuna primerjalne akademske metrike (`SVF fotografija`, `SVF 3D model`, `Razlika SVF`, `MAE [°]`, `RMSE [°]`).
- **Tirnice SGP4 satelitov neposredno čez polarno fotografijo neba (`build_animated_skyplot_figure`, `_render_gnss_skyplot_fragment`):**
  - Krožno maskirana polarna fotografija neba kot ozadje animiranega Skyplota v zavihku `🧭 Animirani Skyplot` s stikalom za vklop/izklop (privzeto VKLOPLJENO) in drsnikom prosojnosti (`20–100 %`, privzeto `75 %`).
- **Kartica in graf primerjave horizonta (`build_horizon_comparison_figure`):**
  - V združenem načinu prikaže 0°–360° primerjavo profila horizonta fotografije vs. 3D satelitskega/LiDAR modela ter vključi metrike fotografije (`SVF`, način, `MAE`/`RMSE`) tudi v predajo konteksta AI Pomočniku (`Vprašaj AI Pomočnika o tej GNSS točki`).
- **Samodejna segmentacija neba/ovir v AI Ground-Truthingu (`ai_pomocnik.py`, `app.py`):**
  - `run_photo_ground_truthing` samodejno izvede `sky_photo.segment_sky_and_obstacles`, vključi deterministične metrike (`detected_photo_type`, `photo_open_sky_pct`, `svf_pct`, povprečna/največja višina ovir) v telemetrijo za Gemini in prikaže mini-zemljevid ter verifikacijsko sliko ovir drug ob drugem v Delovnem okolju 5.

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `app.py`, `ai_pomocnik.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-13] — Faza 5 (1. del): Modul `sky_photo.py` za samodejno segmentacijo neba/ovir iz 360° in terenskih fotografij

### Dodano (`Added`)
- **Nov modul [`sky_photo.py`](file:///home/antigravity/zanlesnik13-cpu/Daljinsko-zaznavanje/sky_photo.py) (čisti `NumPy + Pillow + pillow-heif`, brez težkih ML/OpenCV/SciPy odvisnosti, `< 0,5 s` na sliko, varno za 1 GB RAM):**
  - **Varno nalaganje in samodejna zaznava geometrije (`load_sky_image`, `detect_photo_mode`):** podpora za `HEIC/HEIF/JPG/PNG/WEBP` z EXIF orientacijo in samodejnim prepoznavanjem `equirectangular_360` (2:1 / XMP `GPano`), `fisheye_upward` (krožni ribjeoki posnetki v nebo) in `standard_phone` (klasične fotografije telefona).
  - **Ekvivalentna polarna projekcija Skyplot (`reproject_to_polar_skyplot`):** zenit `90°` v središču, horizont `0°` na robu, sever `0°` zgoraj, vzhod `90°` desno; samodejno obrezovanje črnih robov fisheye leče in zrcaljenje vzhod–zahod (`mirror_east_west`).
  - **Vsevremenska 4-kriterijska segmentacija neba in ovir (`segment_sky_and_obstacles`):** deluje v sončnem, oblačnem/belem in sivem vremenu (CIE Lab prilagodljivi zenitni prototip neba + Sobel/lokalna tekstura + Otsu ločevanje protisvetlobnih silhuet + zapora na strukturnih robovih in radialno zasenčenje od zenita proti horizontu za zanesljivo izločanje belih fasad pri horizontu).
  - **Izračun 360° horizonta in polkrogelnega SVF (`_enforce_radial_horizon_occlusion`):** natančna integracija kosinusno uteženega prostorskega kota $\int \cos(\theta)\sin(\theta)\,\text{sky}(\text{Az},\theta)\,d\theta\,d\text{Az}$ ter izris verifikacijske slike (`render_obstacle_overlay`: rdeče ovire, rahlo zeleno nebo, rumena kontura horizonta).
  - **Združevanje horizonta in metrike za magistrsko nalogo (`fuse_and_compare_horizons`):** načina `photo_only` in `fused` (polni 360° ali sektorski telefon) ter izračun `MAE [°]`, `RMSE [°]`, pristranskosti (`bias [°]`) in razlike $\Delta\text{SVF}\,[\%]$ glede na 3D model ovir.

### Prizadeti moduli (`Modules`)
- `sky_photo.py`, `CHANGELOG.md`

---

## [2026-12-13] — Pohitritev časovnih vrst na < 30 s (GEE-first + hitri STAC), pregledna združena karta in popravki za tablico v `Več točk`

### Dodano (`Added`)
- **Strežniške skalarne časovne vrste v Google Earth Engine (`compute_gee_timeseries`):** nova funkcija v `gee_engine.py` izračuna oblačno maskirano časovno vrsto (`Sentinel-2 SR`, `Landsat 5/7/8/9 C2 L2`, `MODIS SR/LST`, `Sentinel-1 GRD`) v enem samem paketnem strežniškem klicu (`reduceRegion`, do 48 časovnih oken, merilo `30–60 m`), kar skrajša večletne in večdesetletne časovne vrste v `AI pomočniku` in `Časovnih vrstah` s 4–5 minut na **< 10–30 sekund**.

### Izboljšano (`Changed / Improved`)
- **Hitri rezervni STAC izračun časovnih vrst (`extract_time_series`):** ob nedosegljivem GEE se vzorčenje samodejno omeji na največ `24` enakomerno razporejenih posnetkov, COG piramide se berejo v grobi ločljivosti (`60–150 m`), vzporednost pa je povečana na `max_workers=6`.
- **Pregledna `Združena karta (vse točke + 3D LoS)` (`_build_mp_combined_map`):** odstranjene so prekrivajoče se krožeče pike satelitov na združeni večtočkovni karti, tako da so jasno vidna oštevilčena stojišča (`T1..Tn`), toplotna karta odprtega neba (`SVF`) z drsnikom prosojnosti, 3D tahimetrične vizure (`LoS`) in puščice predlaganih ekscentrov (animirani sateliti ostanejo izključno na `Posamezna točka` in `Animirani Skyplot`).
- **Izris poligona/pravokotnika na tablici in ohranjanje pogleda:** dodan namig za orodje pravokotnika (⬜), zanesljivo zajemanje geometrije iz `last_active_drawing` in `all_drawings[-1]` v `mp_drawn_polygon` s takojšnjo zeleno oznako `✅ Območje izmere zajeto`, ter samodejno ohranjanje središča/povečave po obstoječih točkah pri preklopu načinov.
- **Jasna oznaka ocene GNSS stojišča (`0–100`) in zgoščeno opozorilo za LiDAR:** izbirnik točk zdaj jasno pojasni pomen ocene v oklepaju (`ocena GNSS stojišča 0–100`), obvestilo ob nedosegljivem LiDAR pa je skrajšano v eno vrstico.

### Popravljeno (`Fixed`)
- **Preprečena ponastavitev pogleda `Posamezna točka` nazaj na `Združena karta`:** radio gumb v zavihku 1 zdaj uporablja stabilen ključ `mp_tab1_view_mode` s statičnimi oznakami brez dinamičnega imena točke, zato preklop med `T7` in `T4` vedno ostane na `Posamezna točka`.

### Prizadeti moduli (`Modules`)
- `gee_engine.py`, `casovne_vrste.py`, `stac_loader.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-12] — Odprava zakasnitve in konflikta klik/poligon v `Več točk`, sočasna animacija satelitov in priporočila odprtega neba na združeni karti

### Dodano (`Added`)
- **Ločen preklopnik načina dela na zemljevidu (`📍 Dodajaj točke s klikom` vs. `📐 Nariši območje izmere (poligon)`):** odpravi konflikt med orodjem za poligon in dodajanjem točk s klikom (v načinu klika `Draw` ni pritrjen, v načinu poligona pa so kliki povsem prezrti; v obeh načinih sta `"center"` in `"zoom"` odstranjena iz `returned_objects`, kar odpravi zakasnitve in zamrzovanje gumbov).
- **Sočasna 24-urna animacija satelitov na združeni karti (`_build_mp_combined_animated_map`):** združena karta v zavihku 1 zdaj vključuje nadzorno vrstico **`▶ Predvajaj / ⏸ Pavza`**, drsnik časa, izbiro hitrosti (`1×/2×/4×`) in sprotno HUD vrstico s številom vidnih satelitov po posameznih točkah (`T1: ... · T2: ...`), pri čemer se sateliti obarvajo glede na lokalni 360° horizont vsake točke.
- **Priporočila odprtega neba za vsako stojišče in optimalna skupna baza (`_find_best_open_sky_for_station`, `_find_network_best_open_sky`):** izračun najbližje odprte lokacije (`SVF ≥ 75 %` ali max SVF v radiju `150 m`) za vsako točko `T1..Tn` ter skupne optimalne GNSS baze/ekscentra z največ jasnimi 3D LoS vizurami, prikazano z markerji (`★ T1`, `⭐ Baza`) na karti in v povzetku pod karto.
- **Drsnik `Prosojnost slojev [%]` (privzeto `45 %`)** nad združeno karto ter **opozorilna pasica ob spremenjenem seznamu točk** (`_mp_analyzed_sig`).

### Izboljšano (`Changed / Improved`)
- **Omejitev degeneriranih vrednosti DOP (`format_dop_display`, `build_gnss_dop_figure`):** skrajne vrednosti (`PDOP > 50`, npr. pri `SVF < 10 %`) se v tabelah in oblačkih izpišejo kot `> 50 (neuporabno)`, os Y v Plotly grafu DOP pa je omejena na `≤ 25` (natančna vrednost ostane v `hover` oblačku), da posamezna špica ne splošči 24-urne krivulje.
- **Zaščita pred dvojnimi kliki (`< 0,8 m`):** v načinu dodajanja s klikom se prezrejo podvojeni kliki bližje kot `0,8 m` od obstoječe točke.

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-12] — Polna 4-zavična analiza po posameznih točkah (`T1`, `T2`, `T3` ...) v večtočkovnem GNSS načinu

### Dodano (`Added`)
- **Popolni podatki po posameznih točkah (`per_point_results`):** [`analyze_multipoint_gnss_and_los`](file:///home/antigravity/zanlesnik13-cpu/Daljinsko-zaznavanje/gnss_plan.py) ob enkratni propagaciji 24-urnih SGP4 efemerid (15-min korak, 96 epoh) in deljeni 3D mreži ovir za vsako stojišče `T1..Tn` izračuna popoln paket: 360° profil horizonta (`horizon_deg`), 24-urne serije `PDOP/HDOP/VDOP/GDOP` in vidnih satelitov, optimalna opazovalna okna, tirnice za animirani Skyplot, geodetsko strategijo, izvoz `TXT/CSV/JSON` ter lokalne meje `±250 m`.
- **Izbirnik točk in 4-zavični podrobni pregled v načinu `Več točk / Območje izmere`:** pod pregledno tabelo razvrstitve in matriko 3D tahimetrične vidnosti je dodan izbirnik analiziranih stojišč (`T1 (XX/100)`, `T2 (XX/100)`, ...) in enaki 4 zavihki kot v načinu `Ena točka`:
  1. `🛰️ Satelitska karta odprtega neba in vidnosti` s preklopom med **Združeno karto (vse točke + 3D LoS)** in **Posamezno točko (`T1`, `T2`, ...)**,
  2. `🧭 Animirani Skyplot in gibanje satelitov` za izbrano točko,
  3. `📈 DOP grafi, optimalna okna in izvoz` (`TXT`, `CSV`, `JSON`) za izbrano točko,
  4. `📥 Prenos GNSS produktov in kvazigeoida` (SP3/CLK/BRDC/EOM/SLO_VRP2016/GPT3) z izpisom koordinat aktivne točke in prednastavljenim datumom izmere.

### Izboljšano (`Changed / Improved`)
- **Enotna ponovna uporaba kode brez podvajanja (`_render_gnss_dop_tab`):** zavihek DOP grafov, optimalnih oken in izvoza (`TXT/CSV/JSON`) je izločen v skupno funkcijo, ki jo uporabljata oba načina (`Ena točka` in `Več točk`).
- **Združena večtočkovna karta:** dopolnjena s sloji `Odprto nebo (SVF)`, `Višina krošenj (Meta/WRI 1 m)` (privzeto izklopljen) in `Zaznane spremembe (novogradnje / poseki)` (privzeto izklopljen) ter poudarjenim obročem trenutno izbrane točke.

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `app.py`, `CHANGELOG.md`, `README.md`

---

## [2026-12-12] — Ohranitev 10 m ločljivosti Sentinel-2 v drsniku Prej/Potem, izboljšave GNSS UI in SSL obvoz za `evode.gov.si`

### Dodano (`Added`)
- **Poravnava mešanih ločljivosti na finje rastrsko omrežje (`_align_to_finer_grid`):** pri primerjavi rastrov različnih ločljivosti (npr. `Landsat 30 m` ↔ `Sentinel-2 10 m`) se grobejši raster vedno prevzorči navzgor na finje `10 m` omrežje, s čimer se ohrani polna prostorska podrobnost posnetkov Sentinel-2.
- **Čiščenje osiromašenih oštevilčenih naslovov (`_clean_ai_report_markdown`):** samodejna sanacija Markdown poročil AI pomočnika odstrani osamljene vrstice z oštevilčenjem (npr. samostojna vrstica `2.` pred odstavkom) in jih pretvori v čiste podnaslove (`### 2. ...`).
- **SSL nadomestni poskus za `evode.gov.si` (`allow_ssl_fallback`):** ob napaki `requests.exceptions.SSLError` (manjkajoči vmesni certifikat SI-TRUST v Linux/oblačnih vsebnikih) prenos `.laz` listov z `evode.gov.si` varno ponovi zahtevo z `verify=False` ob lokalno utišanem opozorilu `InsecureRequestWarning`.

### Izboljšano (`Changed / Improved`)
- **Drsnik Prej/Potem (`execute_temporal_fusion`):** vizualni sloji Sentinel-2 za majhna in srednja območja (≤ 80 km²) se zdaj izrisujejo v izvirni ločljivosti `10 m` in višji širini slike (do `1800 px`) namesto zniževanja na `30 m`.
- **Večtočkovni GNSS zemljevid (`Več točk / Območje izmere`):**
  - Višina in okvir zemljevida sta usklajena z načinom `Ena točka` (`450 px`, `st.container(border=True)`).
  - Privzeti koordinatni sistem pri vnosu točk je nastavljen na **`D96/TM`**.
  - Uvedena je statična osnovna karta (`_build_mp_station_base_map`) z dinamičnim `FeatureGroup`, stalnim ključem `gnss_mp_picker_map`, ohranjanjem `mp_map_center` / `mp_map_zoom` ter deduplikacijo klikov in poligonov, kar odpravi utripanje, zakasnitve in ponastavljanje pogleda ob kliku.
- **Povezave do slovenskih LiDAR portalov:** nedelujoča povezava na `ARSO LiDAR portal` v razdelku `GURS LiDAR` je nadomeščena z delujočima povezavama na `eProstor (JGP)` (`https://ipi.eprostor.gov.si/jgp/data`) in `CLSS 3D` (`https://clss.si/`).

### Popravljeno (`Fixed`)
- **Privzet izklop sloja `Zaznane spremembe (novogradnje / poseki)`:** sloj sprememb v GNSS karti odprtega neba je zdaj privzeto izklopljen (`show=False`), da karta SVF ostane pregledna (uporabnik ga lahko kadarkoli vklopi v `LayerControl`).
- **Odstranitev podvojenih elementov v GNSS rezultatih:** odstranjen je podvojen gumb `Vprašaj AI Pomočnika o tej GNSS točki` in podvojen napis o nadomestnem modelu ovir pod karto (ostane enoten gumb nad zavihki in enoten opis modela pod karto).

### Prizadeti moduli (`Modules`)
- `casovne_vrste.py`, `ai_pomocnik.py`, `app.py`, `lidar_gurs.py`, `CHANGELOG.md`

---

## [2026-12-11] — Faza 4: Večtočkovno GNSS načrtovanje in 3D tahimetrična optična vidnost (Line-of-Sight)

### Dodano (`Added`)
- **Preklop načina v okolju 4 (`📍 Ena točka` vs. `📐 Več točk / Območje izmere (GNSS + tahimeter)`):** privzeti enotočkovni način ostaja 100 % nespremenjen, večtočkovni način pa omogoča določitev kandidatk na 3 načine: klikanje na zemljevid / risanje poligona z generatorjem mreže kandidatk (`4–9` točk, `generate_candidate_points_in_polygon`), urejanje tabele (`st.data_editor` v WGS84 ali D96/TM z višino instrumenta/prizme, privzeto `1,60 m`) oziroma lepljenje koordinat ter 1-klik 4-točkovni demo primer.
- **Večtočkovno GNSS in 3D tahimetrično jedro (`analyze_multipoint_gnss_and_los`, `compute_3d_tachymetry_los`):**
  - Ena skupna 3D mreža terena in ovir (`±300 m` obrobje okoli vseh točk, do `1500 × 1500 m`) za hitro hkratno vrednotenje vseh točk `T1..Tn` (`SVF [%]`, 24-urni `PDOP`/`HDOP`/`VDOP`, ocena `0–100`, tveganje večpotnosti, priporočena metoda).
  - Vektoriziran izračun 3D optične vidnosti (`Line-of-Sight`) na `2 m` koraku med vsemi pari `(Ti, Tj)` z upoštevanjem ukrivljenosti Zemlje in standardne optične refrakcije (`k = 0,13`), zaznavo najmanjšega odmika nad ovirami (`> 0,35 m`), razdalje in vrste ovire (`stavba` / `vegetacija` / `relief`) ter analizo povezanosti poligonske mreže in priporočil ekscentričnih GNSS navezav.
- **Interaktivna večtočkovna karta, matrika vidnosti in prenos v AI pomočnika (`build_multipoint_ai_summary`):** barvno kodirane oštevilčene oznake (`T1..Tn`), preklopni sloj `🔭 Tahimetrična vidnost (Line-of-Sight)` (polne zelene / črtkane rdeče vizure), razvrstitvena tabela stojišč, tabela vidnosti parov in gumb `🤖 Vprašaj AI Pomočnika o tej večtočkovni mreži`.

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `app.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-11] — 3-stopenjska vsedržavna veriga slovenskih virov LiDAR/DMP (`evode.gov.si` → GURS WCS `DMP` → `gis.arso.gov.si`)

### Dodano (`Added`)
- **Stopnja 1 (`_try_fetch_evode_lidar_tiles`):** samodejno preverjanje in pretočni prenos 1×1 km `.laz` listov (`D96/TM`) z `evode.gov.si` (najprej novejši Cikel 2, nato Cikel 1) z vljudno glavo `User-Agent`, `timeout=(6, 30)` in takojšnjim čiščenjem začasnih `.laz` datotek v `/tmp`.
- **Stopnja 2 (`_try_fetch_gurs_wcs_ndsm`):** rastrski rezervni prenos izreza `700 × 700 m` (`±350 m`, `EPSG:3794`) digitalnega modela površja `DMP` (`SI.GURS.ZPDZ:DMP` / `DMP1`) prek javnega servisa **GURS WCS** (`ipi.eprostor.gov.si` / `prostor4.gov.si`), odštevanje `DMR` (WCS `DMR` ali morfološki teren) in tvorba `2 m` mreže `nDSM` (deluje tudi brez `lazrs`).

### Izboljšano (`Changed / Improved`)
- **Stopnja 3 (`gis.arso.gov.si`) in zgoščena diagnostika vseh 3 virov:** ohranjen obstoječi vzporedni prenos `.laz` listov z `gis.arso.gov.si` kot 3. poskus pred nemotenim preklopom na globalni model `OSM + Meta/WRI 1 m + WorldCover 10 m + Copernicus DEM`; ob nedosegljivosti vseh 3 strežnikov opozorilo izpiše natančen status vseh treh virov ter neposredno povezavo na novi portal GURS **CLSS 2023–2025** (`https://clss.si/`) za ročni prenos `nDMP.tif` ali `GKOT.laz`.

### Prizadeti moduli (`Modules`)
- `lidar_gurs.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-10] — Vljudno iskanje blokov ARSO LiDAR + sloj in status Meta/WRI Canopy Height (1 m)

### Dodano (`Added`)
- **Preklopni sloj `🌲 Višina krošenj (Meta/WRI 1 m)` v `LayerControl` (`gnss_plan.py`, `app.py`):** kadar Meta/WRI Global Canopy Height (1 m) vrne drevesne krošnje (`≥ 2 m`), se izriše prozoren zeleno-gradientni PNG sloj (`show=False` privzeto, znotraj zložljivega `LayerControl` v okolju 4), ki omogoča neposreden vizualni pregled krošenj in drevoredov nad podlago GURS DOF (0,25 m).
- **Ekspliciten status Meta/WRI (`fetch_meta_canopy_height_grid`):** funkcija zdaj vrača `(canopy_grid, meta_status_str)` (`"active (N px, max X.X m)"` ali natančen razlog `GEE nedostopen (...)`); napis modela ovir izpiše `Meta/WRI 1 m` izključno ob uspešnem prenosu, sicer pa jasno navede `(Meta/WRI GEE nedostopen)`.

### Izboljšano (`Changed / Improved`)
- **Vljudno sekvenčno iskanje blokov ARSO LiDAR (`_candidate_blocks_for_tile`, `_probe_arso_tile_head_uncached`):** namesto 28 vzporednih `HTTP HEAD` zahtevkov rezervno iskanje iz indeksa 21.268 listov izbere največ 1–3 najbližje kandidate blokov `b_XX` in jih preveri zaporedno z brskalniško glavo `User-Agent` ter takoj prekine ob `HTTP 403/429/503`.

### Popravljeno (`Fixed`)
- **Napaka projekcije pri `reduceResolution` v Google Earth Engine (`gee_engine.py`):** dodana prostorska omejitev `.filterBounds(region_4326)` in `.setDefaultProjection(ee.Projection("EPSG:3857").atScale(1))` na mozaiku `projects/meta-forest-monitoring-okw37/assets/CanopyHeight` pred `reduceResolution(ee.Reducer.max())`; začasne napake GEE se ne predpomnijo več 24 ur (`_MetaCanopyFetchFailed`).

### Prizadeti moduli (`Modules`)
- `lidar_gurs.py`, `gee_engine.py`, `gnss_plan.py`, `app.py`, `CHANGELOG.md`

---

## [2026-12-10] — Odprava tihega preklopa ARSO/GURS LiDAR + diagnostika in slovenski ortofoto GURS DOF (0,25 m)

### Dodano (`Added`)
- **Slovenski ortofoto GURS DOF (0,25 m) v vseh Leaflet zemljevidih (`add_gurs_dof_basemap`):** dodan uradni javni GURS WMS servis (`https://ipi.eprostor.gov.si/wms-si-gurs-dts/wms`, sloj `SI.GURS.ZPDZ:DOF025`, preverjen `HTTP 200 / image/jpeg`) kot izbirna podlaga **`🇸🇮 Ortofoto GURS (0,25 m)`** v zložljivem `LayerControl` vseh zemljevidov (okolja 1, 2, 3, 4 in 5), pri čemer globalna privzeta podlaga ostaja `Satelitska podlaga (Esri)`.
- **Eksplicitna diagnostika GURS/ARSO LiDAR (`lidar_status`, `lidar_diagnostic`):** modul `lidar_gurs.py` in `gnss_plan.py` zdaj vračata natančno stanje (`ok` / `partial` / `failed` / `outside_slovenia`) in jasen razlog napake (npr. `HTTP 503` / časovna omejitev / manjkajoč `lazrs`), okolje 4 (`GNSS planiranje`) pa prikaže zeleno značko aktivnih listov (`🏔️ GURS/ARSO LiDAR (2 m nDSM) aktiven — listi: TM_...`) ali kompaktno opozorilo z natančnim vzrokom namesto tihega preklopa na OSM.

### Izboljšano (`Changed / Improved`)
- **Zanesljivejši prenos ARSO LiDAR `.laz` (`_fetch_arso_lidar_tiles_uncached`):** standardna glava `User-Agent`, podaljšan časovni rok `timeout=(8, 45)`, 2 poskusa prenosa z zamikom `0,6 s`, predhodno preverjanje `laspy`/`lazrs` (`_check_laz_backend`) ter delno delovanje (`partial`) z uspešno prenesenimi listi, če odpove le robni list.

### Popravljeno (`Fixed`)
- **Neveljavno 24-urno predpomnjenje napak ARSO (`_fetch_arso_lidar_tiles_cached`):** začasne napake (npr. `HTTP 503` ali `timeout`) se ne shranjujejo več v `@st.cache_data(ttl=86400)` (preko interne izjeme `_ArsoLiDARFetchFailed`), zato ponoven poskus takoj znova preveri strežnik ARSO.

### Prizadeti moduli (`Modules`)
- `lidar_gurs.py`, `gnss_plan.py`, `map_overlay.py`, `app.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-10] — Popravek GURS/ARSO LiDAR: interpolacija DMR pod strehami, spajanje vseh 1×1 km listov in poligonska detekcija novogradenj

### Dodano (`Added`)
- **Poligonska detekcija novogradenj (`compute_lidar_dynamic_fusion`):** vsak tloris stavbe OSM se ocenjuje kot celoten poligon (1-piksel erodirana notranjost pri `≥ 9 px`, pogoj `≥ 50 %` prekrivanja z veljavno masko LiDAR `lidar_valid_mask`) z izračunom 85. percentila `lidar_nDSM`; stavba se označi kot oranžna `novogradnja` le, če je `p85 < 2.2 m`, kar odpravlja lažne alarme zaradi 1–2 m robnega zamika OSM ali območij brez podatkov.
- **Zaznava nevrisanih stavb v LiDAR-ju:** celice z `nDSM ≥ 3.0 m` in nizkim `NDVI < 0.25` se dodatno uvrstijo med trdne stavbne ovire (`obs_cls = 2`), tudi če stavba še ni vrisana v OSM.

### Izboljšano (`Changed / Improved`)
- **Vzporedni prenos in spajanje vseh presečnih 1×1 km listov ARSO LiDAR (`_fetch_arso_lidar_tiles_uncached`):** za celotno območje `±350 m` se samodejno razreši blok `b_XX` za vsak presečni list (`1`, `2` ali `4` listi, npr. `TM_503_112, TM_504_112, TM_503_111, TM_504_111`), prenese vzporedno prek `ThreadPoolExecutor(max_workers=4)` v začasno mapo in združi v eno brezšivno `2 m` mrežo brez navpičnih/vodoravnih odrezov na 1 km mejah `D96/TM`.
- **Prikaz vseh naloženih listov:** opis vira ovir v okolju 4 dinamično navaja vse spojene liste (`listi TM_...`).

### Popravljeno (`Fixed`)
- **Manjkajoče strehe stavb v `nDSM` (`process_lidar_pointcloud`):** uvedeno je maskiranje bitov klasifikacije LAS 1.2 (`cls & 0x1F`, da zastavice *Key-point / Synthetic / Overlap* ne izpustijo razredov 2 ali 6), vključitev vseh nešumnih površinskih razredov v `DMP` (`~isin(cls, [7, 18])`, vključno z razredom 1 in 6) z zapolnitvijo izoliranih 1-celičnih mikro-vrzeli znotraj `valid_cells_mask`, ter obvezna linearna interpolacija `DMR` pod tlorisi streh (`scipy.interpolate.griddata(..., method='linear')` + najbližji sosed za robove) **pred** odštevanjem `nDSM = DMP − DMR`.

### Prizadeti moduli (`Modules`)
- `lidar_gurs.py`, `gnss_plan.py`, `CHANGELOG.md`

---

## [2026-12-10] — Samodejni prenos GURS/ARSO LiDAR (`.laz`, D96/TM) na zahtevo za celotno Slovenijo

### Dodano (`Added`)
- **Samodejno odkrivanje blokov in prenos ARSO/GURS LiDAR (`fetch_arso_lidar_tiles`, `resolve_arso_lidar_tile_url`):** vključena je stisnjena referenčna tabela [`arso_lidar_blocks_d96.json.gz`](arso_lidar_blocks_d96.json.gz) za vseh **21.268 slovenskih 1×1 km listov D96/TM** (19 blokov `b_11–b_38`) s takojšnjo 0 ms razrešitvijo URL-ja `https://gis.arso.gov.si/lidar/gkot/laz/b_XX/D96TM/TM_{E}_{N}.laz` ter rezervnim vzporednim `HTTP HEAD` iskanjem.
- **Pretočni prenos `.laz` s takojšnjim čiščenjem `/tmp`:** pretočni prenos (`requests.get(..., stream=True)`) v `tempfile.TemporaryDirectory()`, eksplicitna dodelitev `EPSG:3794` (`D96/TM`, višine `SVS2000`), takojšen izrez na `±350 m` in `2 m` rasterizacija `DMR`/`DMP`/`nDSM`, pri čemer se v `@st.cache_data(ttl=86400, max_entries=12)` predpomnijo samo drobne `2 m` mreže, začasne `.laz` datoteke pa se takoj izbrišejo.
- **Stikalo v okolju 4 (`GNSS planiranje`):** **`🏔️ Samodejno naloži GURS/ARSO LiDAR (2 m nDSM) za Slovenijo`** (privzeto vklopljeno za točke v Sloveniji), prikaz oznake bloka `b_XX` in dinamična navedba lista `TM_...` v opisu vira ovir, z nemotenim preklopom na globalni model izven Slovenije ali ob začasni nedosegljivosti strežnika ARSO.

### Izboljšano (`Changed / Improved`)
- Ročni nalagalnik `.las`/`.laz`/`.tif` ostaja v zložljivi sekciji kot izbirni preglasitveni vir (npr. za lastne posnetke z dronom).

### Prizadeti moduli (`Modules`)
- `lidar_gurs.py`, `arso_lidar_blocks_d96.json.gz`, `gnss_plan.py`, `app.py`, `i18n.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-10] — GURS LiDAR (.las/.laz/GeoTIFF) 2 m DMR/DMP/nDSM in dinamična detekcija novogradenj ter posekov

### Dodano (`Added`)
- **Nov modul [`lidar_gurs.py`](lidar_gurs.py) + `laspy`/`lazrs`:** nativno branje oblakov točk **GURS / ARSO LiDAR** (`.las`, `.laz`) in GeoTIFF `nDSM` (`.tif`) z izrezom `±350 m` okoli GNSS stojišča ter hitro `2 m` rasterizacijo **DMR** (ASPRS razred 2, 10. percentil z interpolacijo pod stavbami), **DMP** (95. percentil brez šuma 7/18), **nDSM** (`DMP − DMR`), razreda **6 (Stavbe)** in razredov **3–5 (Vegetacija)**.
- **D96/TM 1×1 km lokator listov GURS (`get_gurs_lidar_tile_info`):** samodejni izračun uradne oznake lista `TM_{E//1000}_{N//1000}` (ter sosednjih listov ob robu) z neposrednimi povezavami na portala ARSO LiDAR in eProstor ter neblokirajočo poizvedbo (`try_autofetch_arso_lidar_tile`).
- **Dinamična fuzija LiDAR + ažurni OSM + Sentinel-2 (`compute_lidar_dynamic_fusion`):**
  - Zaznava **novogradenj** (`new_building_mask`), kjer ima ažurni tloris stavbe OSM na starejšem LiDAR-ju `nDSM < 2.2 m`, ter samodejno vstavljanje višine stavbe OSM v 3D model ovir.
  - Zaznava **nedavnih posekov dreves** (`cleared_canopy_mask`, kjer ima LiDAR vegetacija `≥ 3 m` na zadnjem Sentinel-2 `NDVI < 0.22` oz. `< 0.12` pozimi) in **verjetno porušenih objektov** (`NDVI > 0.45` brez stavbe OSM) z znižanjem višine na `0 m`.
- **Sloj `🟠 Zaznane spremembe (novogradnje / poseki)`** v Leaflet `LayerControl`, zložljiva sekcija **GURS LiDAR** v okolju 4 (**GNSS planiranje**), 3-kartični KPI povzetek in gumb **Vprašaj AI Pomočnika o tej GNSS točki** s prenosom konteksta LiDAR/sprememb.

### Izboljšano (`Changed / Improved`)
- 72-sektorska žarkovna analiza in 16-smerni izračun Open-Sky SVF v `gnss_plan.py` podpirata natančen `2 m` korak neposredno na združeni mreži GURS LiDAR + OSM/S2 ter uporabljata `2 m` LiDAR DMR za višino stojišča.
- Zaščita JS skripte za nalaganje slik v `app.py`, da nikoli ne prepiše atributa `accept` za `.las`/`.laz`/`.tif` nalagalnike.

### Prizadeti moduli (`Modules`)
- `lidar_gurs.py`, `gnss_plan.py`, `app.py`, `i18n.py`, `requirements.txt`, `README.md`, `CHANGELOG.md`

---

## [2026-12-10] — Preimenovanje v GeoSat Plan, 3D OSM drevesa + Meta/WRI 1 m Canopy in dinamična detekcija sprememb

### Dodano (`Added`)
- **Preimenovanje aplikacije v `GeoSat Plan`** v naslovu brskalnika (`st.set_page_config`), glavnem naslovu vmesnika (`SL`/`EN`), AI pomočniku, tehnični nogi tiskalnih kart (`kartografija.py`) in dokumentaciji (`README.md`).
- **OSM posamezna drevesa in drevoredi v GNSS planiranju:** razširjena enojna poizvedba Overpass (`_fetch_osm_obstacles`) z `node["natural"="tree"]` (privzeto `9.5 m`, krog `3.5 m`) in `way["natural"="tree_row"]` (privzeto `11.0 m`, pas `4 m`) na `5 m` mreži (`_rasterize_osm_trees_5m`).
- **Meta / WRI Global Canopy Height (1 m) preko Google Earth Engine:** nov predpomnjeni pomočnik `fetch_meta_canopy_height_grid` v `gee_engine.py` (`projects/meta-forest-monitoring-okw37/assets/CanopyHeight`, max-redukcija na `5 m` mrežo, filter `< 2.0 m → 0 m`, omejitev `2–45 m`, varna časovna omejitev `8 s`).
- **Dinamična detekcija sprememb (`compute_dynamic_change_detection`):** navzkrižna preverba statičnih krošenj in OSM stavb proti zadnjemu jasnemu **Sentinel-2 L2A** (`NDVI` in `NDBI`) — zaznava verjetnega nedavnega poseka (`cleared_canopy_mask` z dinamičnim znižanjem višine krošenj na `0 m`) in možnih novogradenj izven OSM (`new_building_mask`), z oznako opozorila v okolju 4 in kontekstu AI pomočnika.

### Izboljšano (`Changed / Improved`)
- Združevanje virov krošenj v `classify_surface_obstruction_heights` z `np.maximum.reduce([meta_canopy_grid, osm_tree_grid, worldcover_tree_grid])` ter dinamični opis aktivnih virov modela ovir v okolju **GNSS planiranje** in kartici AI pomočnika.

### Popravljeno (`Fixed`)
- Preprečevanje lažnih ovir krošenj na območjih nedavnega poseka ter ohranjena polna odprtost stadionov, cest in trgov (`SVF ≥ 75 %`).

### Prizadeti moduli (`Modules`)
- `app.py`, `i18n.py`, `kartografija.py`, `gnss_plan.py`, `gee_engine.py`, `ai_pomocnik.py`, `README.md`, `CHANGELOG.md`

---

## [2026-12-10] — Dokumentacija za akademski pregled, stabilnost AI odgovorov in terenska validacija

### Dodano (`Added`)
- Celovita akademska dokumentacija v `README.md` s pregledno tabelo vseh virov podatkov in API-jev, metodologijo 5 delovnih okolij ter strukturiran kronološki `CHANGELOG.md`.
- Neposreden 1-klik prehod iz kartice terenske validacije (*Ground-Truthing*) v delovno okolje **GNSS planiranje** s samodejnim prenosom koordinat.
- Legenda razredov **ESA WorldCover 10 m** v kartici terenske validacije.

### Izboljšano (`Changed / Improved`)
- Povečana omejitev izhodnih žetonov (`maxOutputTokens = 8192`) in omejen `thinking_budget` za model `gemini-4-hydrogen` s samodejnim zaznavanjem predčasnega odreza (`MAX_TOKENS`) in dopolnitvenim preklopom na `gemini-3.8-flash`.
- Prioritizacija `gemini-4-hydrogen` pri preklopu na plačljivi ključ API, sinhronizirana oznaka aktivnega modela ter ohranitev naložene fotografije ob ponovnem poskusu (*Ponovi*).
- Postavitev zemljevida in gumba za skok v GNSS na vrh kartice terenske validacije ter izostritev prekrivala Sentinel-2 RGB.

### Popravljeno (`Fixed`)
- Prijava uporabnikov: preprečeno zaklepanje zaradi samodejne velike začetnice gesla na mobilnih napravah in dodana 30-dnevna obstojnost seje ob osvežitvi strani.
- Nalaganje fotografij na tablicah (Samsung Gallery / My Files): prilagojen `accept=*/*` za ohranitev metapodatkov EXIF GPS.
- Odstranjene surove oznake `<br>` in `None` v tabeli terenske validacije ter dodan samodejni ponovni poskus ob napaki GitHub HTTP 500 pri sinhronizaciji.

### Prizadeti moduli (`Modules`)
- `README.md`, `CHANGELOG.md`, `ai_pomocnik.py`, `app.py`, `auth.py`, `github_sync.py`

---

## [2026-12-09] — Polna podpora HEIC/HEIF in natančno luščenje EXIF GPS/kompasa

### Dodano (`Added`)
- Polna podpora za fotografije v formatu **HEIC/HEIF** preko knjižnice `pillow-heif` s samodejno pretvorbo v orientiran JPEG za predogled in analizo v modelu Gemini.

### Popravljeno (`Fixed`)
- Natančno branje pod-IFD za GPS (`0x8825`) in azimuta kompasa iz metapodatkov **EXIF/XMP** v fotografijah HEIF/JPEG s samodejno sinhronizacijo smeri kamere v AI pomočniku.
- Prilagojen atribut nalaganja slik (`image/*`) za neposredno odpiranje galerije na Android/iOS napravah.

### Prizadeti moduli (`Modules`)
- `ai_pomocnik.py`, `app.py`, `requirements.txt`

---

## [2026-12-08] — Avtomatska terenska validacija (EXIF Ground-Truthing) v AI pomočniku

### Dodano (`Added`)
- Samodejno luščenje koordinat GPS, azimuta kompasa, nadmorske višine in časa iz terenskih fotografij v AI pomočniku s samodejno satelitsko terensko validacijo (*in-situ Ground-Truthing*: Sentinel-2, ESA WorldCover, Copernicus DEM).

### Prizadeti moduli (`Modules`)
- `ai_pomocnik.py`, `app.py`, `geodezija_crs.py`

---

## [2026-12-07] — 3D stavbe iz OSM za GNSS, MODIS 11A2 LST, globalno iskanje krajev in skupni RGB razteg

### Dodano (`Added`)
- Globalno iskanje krajev s sprotno dopolnitvijo (*type-ahead autocomplete*) preko `streamlit-searchbox` in **Photon API** (s prednostjo za večja mesta in Slovenijo).
- Razširitev logaritemskega drsnika radija AOI do **500 km** in **1000 km** za velika regionalna območja.

### Izboljšano (`Changed / Improved`)
- Zamenjava vrstic gumbov z čistimi spustnimi seznami pri spektralnih indeksih in brezoblačnem mozaiku ter preureditev kontrol v **Kartografiji** v 4 kompaktne zavihke s fiksnim živim predogledom.
- Privzeto skrčenje nadzorne plošče slojev (`LayerControl`) na vseh Leaflet zemljevidih.

### Popravljeno (`Fixed`)
- **GNSS 3D model ovir:** zamenjava razreda 50 (WorldCover) z dejanskimi tlorisi in višinami stavb iz **OpenStreetMap Overpass API** na **5 m** mreži (z 10 m vplivnim pasom), zato stadioni, ceste in trgi pravilno izkazujejo odprto nebo.
- **MODIS 11A2 LST:** popravljeno nalaganje in skaliranje termalnega kanala (`DN × 0.02 − 273.15 [°C]`).
- **Zimski Sentinel-2 RGB:** odpravljen barvni odtenek s skupnim oblačno robustnim raztegom odbojnosti (*joint reflectance stretch*).
- **Interaktivni zemljevidi:** odstranjeno utripanje in vračanje povečave (`zoom snap-back`) z uporabo posodobitev `feature_group_to_add`.

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `stac_loader.py`, `analize.py`, `map_overlay.py`, `kartografija.py`, `app.py`, `requirements.txt`

---

## [2026-12-06] — Nadgradnja tiskalne kartografije in ergonomija izbire AOI

### Dodano (`Added`)
- Stopničasti logaritemski drsnik radija AOI, prehodni (*click-through*) sloji na zemljevidih AOI/GNSS ter poudarjene aktivne časovne prednastavitve.

### Popravljeno (`Fixed`)
- Samodejni izris živega predogleda tiskalne karte ob odprtju okolja **Kartografija** in zanesljivo ročno X/Y pozicioniranje elementov na tablicah.

### Prizadeti moduli (`Modules`)
- `kartografija.py`, `app.py`, `map_overlay.py`

---

## [2026-12-05] — Poenotenje AI pomočnika z delovnimi okolji 1–4, 4–5× pohitritev AI in QGIS-stil Kartografije

### Dodano (`Added`)
- **Kartografija:** prosti X/Y urejevalnik postavitve po zgledu QGIS, 6 oznak severa, nalaganje lastnih simbolov z odstranitvijo ozadja, podpora za sloje GEE in AI pomoč pri oblikovanju karte.
- **Časovne vrste:** nadgradnja primerjave datumov $t_1 / t_2$ s takojšnjim predpomnjenim preklopom med RGB in indeksi ter neposrednim prenosom točnega aktivnega sloja v Kartografijo.
- **GNSS Open-Sky zemljevid:** tekoča animacija gibanja satelitov (*Play/Pause*) na odjemalski strani.
- Poenotenje vseh kart, GEE mozaikov, animiranih GNSS Open-Sky slojev ($\pm 1.4\text{ km}$), IERS EOM 150 s in 300 DPI predogledov med AI pomočnikom in delovnimi okolji 1–4.

### Izboljšano (`Changed / Improved`)
- **4–5× hitrejši AI pomočnik:** vzporedno nalaganje epoh, omejitev na 8–10 epoh, dinamično skaliranje ločljivosti, hiter preklop ob napaki 429 in leno ustvarjanje GIF.
- Dodan povzetek *TL;DR* in zavijanje zavihkov AI kart v `@st.fragment` za odpravo skakanja strani.

### Popravljeno (`Fixed`)
- Odpravljena neskončna zanka ponovnega zagona pri stikalu GEE v okolju 2, napaka `StreamlitWidgetAlreadyInstantiatedError` pri drsniku AOI, zamujeni prvi klik gumba za izračun GNSS ter pretemen razteg Landsat RGB.
- Prednostna raba latiničnih imen krajev za preprečevanje manjkajočih znakov (*tofu*) v tiskalni kartografiji.

### Prizadeti moduli (`Modules`)
- `ai_pomocnik.py`, `kartografija.py`, `gnss_plan.py`, `gee_engine.py`, `casovne_vrste.py`, `map_overlay.py`, `app.py`

---

## [2026-12-04] — Razširjeni kontekstni sloji za GNSS (±1.4 km) in IERS EOM 150 s

### Dodano (`Added`)
- Podpora za časovni korak **150 s** pri prenosu matrike orientacije Zemlje **IERS EOM (`ITRF → ICRF`)**.
- Sloji **Copernicus DEM**, **ESA WorldCover 10 m** in **Sentinel-2 NDVI** na GNSS zemljevidu, razširjeni na enotno območje **$\pm 1.4\text{ km}$**.

### Popravljeno (`Fixed`)
- Ohranitev točnih koordinat GNSS stojišča v AI pomočniku brez odmika zaradi geokodiranja, prilagojena predloga terenskih ukrepov ter poravnava 5-kartične vrstice KPI.

### Prizadeti moduli (`Modules`)
- `gnss_ephemerides.py`, `gnss_plan.py`, `ai_pomocnik.py`, `app.py`

---

## [2026-12-03] — Združitev v 5 delovnih okolij, prenova vmesnika in GEE za velika območja

### Dodano (`Added`)
- Brezšivna vizualizacija velikih območij (> 250 km²) za **Sentinel-2**, **Landsat** in **Sentinel-1** ter spektralne indekse in brezoblačne mozaike preko strežniških ploščic **Google Earth Engine**.
- Zložljiv sinhroniziran izbirnik AOI v delovnem okolju **2. Časovne vrste in nesreče**.

### Izboljšano (`Changed / Improved`)
- **Preoblikovanje arhitekture v 5 logičnih delovnih okolij** (združitev prvotnih okolij 1 in 2 v enotno okolje **1. Posnetki, analize in relief**).
- Celostna grafična prenova uporabniškega vmesnika (svetla kartografska barvna shema, tipografija *IBM Plex Sans* s `tabular-nums`, odprava nepotrebnega gnezdenja kartic in uporaba `@st.fragment` proti skakanju strani).
- Takojšnje odpiranje okolja **GNSS planiranje** brez blokirajočih omrežnih klicev in sproten prikaz korakov izračuna.

### Popravljeno (`Fixed`)
- Popravljeni podpisi funkcij `progress_cb` v `gee_engine.py`, `NameError` v GEE mozaiku, varna rezerva histograma indeksov, ponovno centriranje ob iskanju kraja ter osvežitev tedna GPS / DOY.

### Prizadeti moduli (`Modules`)
- `app.py`, `gee_engine.py`, `gnss_plan.py`, `kartografija.py`, `analize.py`, `i18n.py`

---

## [2026-12-02] — IERS EOM (ITRF → ICRF), kalibracija GNSS ovir in revizija celotne kode

### Dodano (`Added`)
- Prenosnik matrik in kvaternionov orientacije Zemlje **IERS Earth Orientation Matrix (`ITRF → ICRF`)** iz pariškega observatorija (`hpiers.obspm.fr`) ter izbira enodnevnega ali večdnevnega načina prenosa efemerid.

### Izboljšano (`Changed / Improved`)
- **GNSS 24-urni graf DOP:** samodejna logaritemska skala z dinamičnim razponom do `1000` (brez odreza pri `y = 100`) in senčenjem intervalov z manj kot 4 sateliti.
- **GNSS analiza ovir:** vektorsko senčenje horizonta za karto odprtega neba, začetek bližnjega žarkovnega sledenja pri `10 m`, umerjanje ocene večpotja (*multipath*) in kakovosti točke.
- Onemogočeno nenamerno povečevanje grafov Plotly na dotik po celotni aplikaciji.

### Popravljeno (`Fixed`)
- Obsežna revizija kode po vseh modulih (podpisi funkcij, i18n ključi, omejitve datumov, JSON serializacija, robni numerični primeri).
- Prednostna razrešitev `GFZ0OPSFIN` na zrcalih pred rezervno `MGEX RAP`, posodobljen razčlenjevalnik **NOAA Kp JSON** in popravljeno nalaganje **ESA WorldCover 10 m** iz STAC.

### Prizadeti moduli (`Modules`)
- `gnss_ephemerides.py`, `gnss_plan.py`, `ai_pomocnik.py`, `app.py`, `i18n.py`

---

## [2026-12-01] — Prenos uradnih GNSS produktov, SLO_VRP2016/Koper, GPT3 in dvojni ključ Gemini

### Dodano (`Added`)
- Nov modul **`gnss_ephemerides.py`** za večdnevni prenos uradnih GNSS produktov (**CODE**, **ESOC**, **IGS**, **GFZ**, **BKG/CDDIS/SOPAC/WHU**): `BRDC` (RINEX v2/v3), `SP3` (`ULT`/`RAP`/`FIN`), `CLK`, `ERP`, `DCB/OSB` (`BIA`), `IONEX`, `ANTEX` (`igs20.atx`, `NGS ANTCAL`).
- Neposreden prenos slovenskega državnega kvazigeoida **`SLO_VRP2016/Koper`** (`GEM`, `GRD/GRI`, `XYZ`), troposferskega modela **`GPT3`** in 1-klik geodetske predloge z izvozom v ZIP.
- Integracija prenosa GNSS efemerid in *zero-LLM* ponovnega prikaza v AI pomočnik.
- Prednostna veriga modelov **Gemini 4 Hydrogen → 3.8 Flash → 3.6 Flash** s samodejnim preklopom med brezplačnim in plačljivim ključem API.

### Izboljšano (`Changed / Improved`)
- Integracija **ESA WorldCover 10 m** v GNSS planiranje (preprečitev zamenjave travnikov za gozd), visokokontrastna barvna shema za karto odprtega neba in razširitev konteksta Sentinel-2 RGB na `±1400 m`.

### Popravljeno (`Fixed`)
- Odstranjeno zrcalo `igs.ign.fr`, dodano predpomnjenje tedenskih seznamov na zrcalih BKG/IGS/WHU/SOPAC, pravilno ujemanje tedenskih nedeljskih datotek `ERP` (`07D`) ter poenotena matematika SVF/zakritja in oznaka NOAA Kp.

### Prizadeti moduli (`Modules`)
- `gnss_ephemerides.py`, `gnss_plan.py`, `ai_pomocnik.py`, `app.py`

---

## [2026-11-30] — Namensko delovno okolje GNSS planiranje s pravimi tirnicami SGP4

### Dodano (`Added`)
- Samostojno delovno okolje **GNSS planiranje** z neposrednim izborom točke na zemljevidu, večsistemskim vnosom koordinat (**D96/TM**, **D48/GK**, **WGS84**, **UTM**) in pravimi 4-konstelacijskimi tirnicami **CelesTrak SGP4** (`GPS`, `GLONASS`, `Galileo`, `BeiDou`).
- Karta odprtega neba na satelitski podlagi, združena maska ovir DEM + Sentinel-2, animiran 4-konstelacijski Skyplot s časovnim drsnikom, iskalnik optimalnega časovnega okna, indeks **NOAA Kp** in izvoz terenskega načrta.
- Integracija 4-konstelacijskega GNSS planiranja in vizualne analize terenskih fotografij ovir v AI pomočnik.

### Popravljeno (`Fixed`)
- Poenotena matematika KPI/tabel sprememb $\Delta$ v AI pomočniku in odzivnost KPI kartic na tablicah.

### Prizadeti moduli (`Modules`)
- `gnss_plan.py`, `geodezija_crs.py`, `ai_pomocnik.py`, `app.py`

---

## [2026-11-26] — Google Earth Engine (GEE), MODIS, polarni CRS in Zero-LLM Replay

### Dodano (`Added`)
- Nov modul **`gee_engine.py`** za strežniško obdelavo celinskih in večdesetletnih analiz preko **Google Earth Engine** s samodejno inicializacijo iz `st.secrets`.
- Celinski in polarni način s senzorjem **MODIS** (`modis-09A1-061` 500 m, `modis-11A2-061` 1 km) ter polarnima stereografskima projekcijama (**`EPSG:3413`** za Arktiko in **`EPSG:3031`** za Antarktiko).
- 1-klik gumb ***Zero-LLM Visual Replay*** za takojšnjo ponovno vizualizacijo kart, $\Delta$ sprememb in Timelapse za shranjene AI pogovore brez ponovnega klica LLM.
- Ročno izločanje posameznih sličic in filtriranje po senzorjih v vizualnem **Timelapse**.

### Izboljšano (`Changed / Improved`)
- Pohitritev analiz GEE z združenimi statističnimi klici, 4-nitnimi predogledi, dvostopenjskim brezvrzelim medianim mozaikom in samodejnim rezervnim preklopom na STAC.

### Popravljeno (`Fixed`)
- Reprojekcija prekrival Leaflet v `EPSG:3857` za natančno poravnavo na polarnih območjih, normalizacija `start_datetime` za 8-dnevne mozaike MODIS in varno čiščenje `GEE_PROJECT_ID`.

### Prizadeti moduli (`Modules`)
- `gee_engine.py`, `stac_loader.py`, `geodezija_crs.py`, `map_overlay.py`, `ai_pomocnik.py`, `casovne_vrste.py`, `app.py`

---

## [2026-11-25] — Večsenzorska fuzija, 6 novih indeksov, uporabniški računi in GitHub sinhronizacija

### Dodano (`Added`)
- Novi moduli **`auth.py`**, **`projekti.py`** in **`github_sync.py`** za uporabniško prijavo, shranjevanje projektov, kartografskih predlog, več pogovornih niti v AI pomočniku (preimenovanje, pripenjanje, brisanje, urejanje) ter samodejno oblačno sinhronizacijo na GitHub.
- 6 dodatnih spektralnih indeksov z informativnimi karticami (**EVI**, **SAVI**, **NDMI**, **NDRE**, **BSI**, **BAI**) ter večsenzorska fuzija (**Landsat + Sentinel-2**, **SAR + Optika**, **Optika + Termalno**).
- Zaznava novonastalih proglacialnih jezer preko $\Delta\text{NDWI}$ in vodno korigiranega $\Delta\text{NDSI}$ ter ločitev pred-1990 vizualnega arhiva od radiometrično zanesljive osnove ($\ge 1990$).
- Interaktivni drsnik $t_1 / t_2$, karta sprememb $\Delta$ in vizualni Timelapse GIF neposredno v pogovoru AI pomočnika.

### Popravljeno (`Fixed`)
- Odpravljeni črni šivi med ploščicami Sentinel-2 z mozaikiranjem ob upoštevanju `nodata` in prosojnega kanala alfa, popravljena poravnava metričnih rastrov in delovanje kolesca miške na Leaflet zemljevidih.

### Prizadeti moduli (`Modules`)
- `auth.py`, `projekti.py`, `github_sync.py`, `analize.py`, `stac_loader.py`, `casovne_vrste.py`, `ai_pomocnik.py`, `map_overlay.py`, `app.py`

---

## [2026-11-24] — QGIS-stil kartografskega urejevalnika in pogovorni AI agent

### Dodano (`Added`)
- Nadgradnja **`kartografija.py`** v urejevalnik tiskalnih kart po zgledu QGIS (`MapLayoutConfig`, pozicioniranje elementov, vstavna pregledna karta, slogi koordinatne mreže, 300 DPI PDF/PNG) s povezavo iz AI pomočnika.
- Nadgradnja **`ai_pomocnik.py`** v celovit pogovorni agent Gemini s podporo pojasnjevalnemu načinu in preklopnim satelitskim slojem.

### Popravljeno (`Fixed`)
- Preoblikovan drsnik **Prej / Potem** kot samostojna komponenta Leaflet 1.9.4 z zanesljivim obrezovanjem slojev in podporo za dotik.

### Prizadeti moduli (`Modules`)
- `kartografija.py`, `ai_pomocnik.py`, `map_overlay.py`, `app.py`

---

## [2026-11-22 – 2026-11-23] — Relief (Copernicus DEM 30 m), LST, NDSI in globalni auto-UTM

### Dodano (`Added`)
- Nov modul **`relief.py`**: analiza reliefa iz **Copernicus DEM GLO-30** (naklon, ekspozicija, senčeni relief, vzdolžni profil **A → B**) in merilno orodje na zemljevidu.
- Temperatura površja **Landsat LST [°C]**, spremljanje snega in ledenikov (**NDSI** z določitvijo snežne meje iz DEM) ter samodejni globalni **WGS 84 / UTM** (`EPSG:326xx` / `327xx`).
- Konfiguracija `.devcontainer/devcontainer.json` za GitHub Codespaces ter 4-nitno vzporedno nalaganje časovnih vrst.

### Popravljeno (`Fixed`)
- Izločanje pasov **Landsat 7 SLC-off**, čiščenje napak Landsat 5 in nadgradnja primerjalnika za 2–3 datume.

### Prizadeti moduli (`Modules`)
- `relief.py`, `geodezija_crs.py`, `stac_loader.py`, `analize.py`, `casovne_vrste.py`, `app.py`, `.devcontainer/devcontainer.json`

---

## [2026-11-21] — Faze 1–5: Slippy zemljevid, kartografija, nesreče, AI pomočnik in GNSS

### Dodano (`Added`)
- **Faza 1 (`map_overlay.py`):** interaktivni satelitski slippy-map prikazovalnik z nadzorom prosojnosti in preklapljanjem slojev.
- **Faza 2 (`kartografija.py`):** geodetski kartografski izvoz z mrežo D96/TM, merilom, oznako severa in legendo (300 DPI PDF/PNG).
- **Faza 3 (`nesrece.py`):** hitra ocena naravnih nesreč (poplave SAR, požari `dNBR`, vetrolom $\Delta\text{NDVI}$) s slovenskimi študijskimi primeri.
- **Faza 4 (`ai_pomocnik.py`):** vgrajeni AI pomočnik (Gemini API + lokalni razčlenjevalnik) s prenosom v Kartografijo.
- **Faza 5 (`gnss_plan.py`):** prva različica modula za GNSS načrtovanje (Skyplot, DOP, maska ovir DEM + Sentinel-2).

### Popravljeno (`Fixed`)
- Odklenjen zgodovinski izbirnik datumov od leta **1984** dalje, filtriranje 90 % pokritosti pasu AOI in časovno vzorčenje.

### Prizadeti moduli (`Modules`)
- `map_overlay.py`, `kartografija.py`, `nesrece.py`, `ai_pomocnik.py`, `gnss_plan.py`, `stac_loader.py`, `app.py`

---

## [2026-11-18 – 2026-11-20] — Začetek projekta in večsenzorsko jedro (Sentinel-2, Landsat, Sentinel-1)

### Dodano (`Added`)
- Začetna zasnova platforme (`app.py`, `geodezija_crs.py`, `stac_loader.py`, `analize.py`, `casovne_vrste.py`, `i18n.py`) z dvojezičnim vmesnikom (`SL`/`EN`) in sistemom **D96/TM (`EPSG:3794`)**.
- Podpora za **Sentinel-2 L2A**, **Landsat C2 L2 (1984–danes)** in **Sentinel-1 SAR RTC** preko Microsoft Planetary Computer STAC API, interaktivno risanje poligonov (`rio.clip`) in izvoz GeoTIFF.
- Vizualni **Timelapse GIF**, primerjava Prej/Potem, spektralni podpis točke, hitra 4-razredna raba tal, brezoblačni mediani mozaik ter geokodiranje krajev (**Photon** + **Nominatim**).

### Prizadeti moduli (`Modules`)
- `app.py`, `geodezija_crs.py`, `stac_loader.py`, `analize.py`, `casovne_vrste.py`, `i18n.py`, `test_step1.py`
