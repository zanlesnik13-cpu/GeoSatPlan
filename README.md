# GeoSat Plan — Geodetska spletna platforma za daljinsko zaznavanje in GNSS planiranje

**GeoSat Plan** je modularna spletna aplikacija v **Pythonu** in **Streamlitu**, namenjena geodetsko natančni obdelavi večsenzorskih satelitskih posnetkov, analizi reliefa in naravnih nesreč, tiskalni kartografiji, 4-konstelacijskemu načrtovanju meritev GNSS ter terenski validaciji s pomočjo deterministično podprtega AI pomočnika.

Platforma združuje **5 delovnih okolij**:
1. **Posnetki, analize in relief** *(lokalno pretakanje COG preko STAC do 250 km² in oblačna obdelava GEE za večja območja)*
2. **Časovne vrste in nesreče** *(večletni trendi, $\Delta = t_2 - t_1$, Prej/Potem drsnik, Timelapse, poplave/požari/vetrolom)*
3. **Kartografija** *(tiskalne karte do 300 DPI v PDF/PNG z geodetsko koordinatno mrežo in prostim urejevalnikom postavitve)*
4. **GNSS planiranje** *(tirnice SGP4, matrika DOP, 3D model ovir OSM stavbe & drevesa + Meta/WRI 1 m Canopy + WorldCover + Sentinel-2 dinamični filter + DEM, analiza SVF ter prenos uradnih GNSS produktov)*
5. **AI pomočnik** *(3-stopenjski deterministični delovni tok + terenska validacija fotografij z EXIF GPS/kompasom)*

- **Dvojezični uporabniški vmesnik:** sproten preklop med **slovenščino (`SL`)** in **angleščino (`EN`)** v stranski vrstici (`i18n.py`).
- **Geodetski koordinatni sistemi (`geodezija_crs.py`):** slovenski državni sistem **D96/TM (`EPSG:3794`)**, stari državni sistem **D48/GK (`EPSG:3912`)**, globalni **WGS 84 (`EPSG:4326`)**, samodejni lokalni **WGS 84 / UTM (`EPSG:326xx` / `EPSG:327xx`)** po vsem svetu ter polarni stereografski projekciji za Arktiko (**`EPSG:3413`**, $\varphi \ge 70^\circ$) in Antarktiko (**`EPSG:3031`**, $\varphi \le -65^\circ$).
- **Uporabniški profili in oblačna hramba (`auth.py`, `projekti.py`, `github_sync.py`):** shranjevanje projektov, kartografskih predlog in zgodovine AI pogovorov z izbirno samodejno sinhronizacijo na GitHub.

---

## Viri podatkov in zunanji servisi

V spodnji tabeli so zbrani vsi dejanski podatkovni viri, zbirke in programski vmesniki (API), ki jih aplikacija uporablja v izvorni kodi:

| Področje / Vir | Ponudnik / API / Zbirka | Prostorska / časovna ločljivost | Namen v aplikaciji |
|---|---|---|---|
| **GNSS efemeride (načrtovanje)** | **CelesTrak / NORAD GP TLE** (`gps-ops`, `glo-ops`, `galileo`, `beidou`), propagator `sgp4` | Globalno / sprotni elementi TLE (predpomnjeni) | Izračun tirnic 4 konstelacij (GPS, GLONASS, Galileo, BeiDou), Skyplot, število vidnih satelitov in 24-urni potek DOP |
| **Vesoljsko vreme** | **NOAA SWPC** (`planetary_k_index_1m.json`, `noaa-planetary-k-index.json`) | Globalno / 1-minutno in 3-urno | Prikaz geomagnetnega indeksa $K_p$ v živo za oceno ionosferskih motenj pri GNSS izmeri |
| **Uradni GNSS produkti (naknadna obdelava)** | **CODE** (`zhw-b.s3.cloud.switch.ch`), **ESOC** (`navigation-office.esa.int`, `gssc.esa.int`), **IGS**, **GFZ**, **BKG** (`igs.bkg.bund.de`), **CDDIS** (`cddis.nasa.gov`), **SOPAC**, **WHU**: `BRDC` (RINEX v2/v3), `SP3` (`ULT`/`RAP`/`FIN`), `CLK`, `ERP`, `DCB/OSB` (`BIA`), `IONEX`, `ANTEX` (`igs20.atx`, `NGS ANTCAL ngs20.atx`) | Dnevno / 30 s – 15 min epoh (odvisno od produkta) | Večdnevni prenos uradnih orbit, ur, ionosferskih modelov in antenskih kalibracij s preverjanjem razpoložljivosti in pakiranjem v ZIP |
| **Orientacija Zemlje (EOM)** | **IERS Earth Orientation Center — Observatoire de Paris** (`hpiers.obspm.fr/eop-pc/products/matrice/rotation.php`) | Časovni korak `150 s`, `300 s`, `900 s` ali `3600 s` | Prenos transformacijskih matrik in kvaternionov orientacije Zemlje (**`ITRF → ICRF`** / ECEF → ECI) |
| **Slovenski kvazigeoid in troposfera** | **GURS / Geoservis / PROJ CDN** (`SLO_VRP2016/Koper`: `GEM`, `GRD/GRI`, `XYZ`, `si_gurs_SLO-VRP2016-Koper.tif`) in **TU Wien** (`GPT3`: `gpt3_1.grd`, `gpt3_5.grd`) | Državna mreža SLO / globalna mreža $1^\circ$ in $5^\circ$ | Referenčni višinski model za pretvorbo elipsoidnih v normalne/ortometrične višine (Leica Infinity, Trimble, QGIS) in troposferski model |
| **3D model ovir za GNSS** | **GURS / ARSO / eVode LiDAR & DMP** (3-stopenjska veriga za celotno Slovenijo: `evode.gov.si` Cikel 2/1 `.laz` → **GURS WCS** `700×700 m` `DMP` GeoTIFF → `gis.arso.gov.si` `.laz`, ter ročni uvoz **CLSS 2023–2025** `clss.si` `nDMP.tif` / `GKOT.laz`), **OpenStreetMap Overpass API** (`way/relation["building"]`, `node["natural"="tree"]`, `way["natural"="tree_row"]`), **Meta / WRI Global Canopy Height** (`projects/meta-forest-monitoring-okw37/assets/CanopyHeight` preko GEE), **ESA WorldCover** (`esa-worldcover` v200/2021), **Sentinel-2 L2A** (dinamični filter `NDVI`/`NDBI`), **Copernicus DEM GLO-30** (`cop-dem-glo-30`) | GURS LiDAR/WCS `2 m` DMR/DMP/nDSM (`±350 m`), OSM stavbe & drevesa `5 m`, Meta krošnje `1 m → 5 m p75` (nadomesti WorldCover na odprtih površinah), WorldCover `10 m` (fallback), topografski horizont `30 m` (`±5 km`) | Sinteza 3D ovir po 360° (72 sektorjev po 5°), dinamična zaznava novogradenj (OSM nad praznim LiDAR-jem) in posekov (Sentinel-2), žarkovna analiza za SVF, karta odprtega neba (`±1.4 km`) in iskanje najbližje odprte točke |
| **Satelitski posnetki (lokalno ≤ 250 km² — STAC / COG)** | **Microsoft Planetary Computer STAC API** (`planetarycomputer.microsoft.com/api/stac/v1`): `sentinel-2-l2a`, `landsat-c2-l2`, `sentinel-1-rtc`, `modis-09A1-061`, `modis-11A2-061`, `cop-dem-glo-30`, `esa-worldcover` | S2 `10–20 m` (2015–danes), Landsat `30 m` (1984–danes), S1 SAR `10 m`, MODIS `500 m–1 km` (8-dnevni), DEM `30 m` | Pretočno nalaganje oblačnih rastrov (COG) z natančnim izrezom po poligonu, izračun 13 spektralnih indeksov, LST, SAR vodne maske in GeoTIFF izvoz |
| **Velika regionalna območja (> 250 km² — oblačna obdelava)** | **Google Earth Engine (`gee_engine.py`)**: `COPERNICUS/S2_SR_HARMONIZED`, `LANDSAT/LC08–09/C02/T1_L2`, `LANDSAT/LT05–LE07/C02/T1_L2`, `MODIS/061/MOD09A1`, `CanopyHeight` | Prilagodljiva ločljivost do radija `500 km` / `1000 km` (ter `1 m → 5 m` za krošnje) | Strežniško oblačno maskiranje, brezoblačni mediani mozaiki, regionalne časovne vrste, celinske spremembe in 1 m višina krošenj za GNSS |
| **Geokodiranje in kartografske podlage** | **Photon API** (`photon.komoot.io/api/`) + **Nominatim** (`nominatim.openstreetmap.org/search`), **GURS DOF025 WMS** (`ipi.eprostor.gov.si/wms-si-gurs-dts/wms`, sloj `SI.GURS.ZPDZ:DOF025`), **Esri World Imagery**, **OpenStreetMap**, **OpenTopoMap** | GURS ortofoto Slovenija `0,25 m` (`DOF025`), globalno sprotno iskanje krajev in slojne podlage | Iskanje lokacij s samodokončanjem (`streamlit-searchbox`) in interaktivni zemljevidi (Leaflet / Folium z 1-klik preklopom na GURS DOF 0,25 m) |
| **AI pomočnik in terenska validacija** | **Google Gemini REST API** (`generativelanguage.googleapis.com/v1beta/models`: `gemini-4-hydrogen`, `gemini-3.8-flash`, `gemini-3.6-flash`), **Pillow** + **pillow-heif** | Besedilni in multimodalni pozivi (`maxOutputTokens = 8192`); fotografije `JPG`, `PNG`, `WEBP`, `HEIC/HEIF` | Usmerjanje uporabniških poizvedb, interpretacija izračunanih metrik, luščenje EXIF GPS (`0x8825`) in azimuta kompasa (EXIF/XMP) za terensko validacijo |

---

## Kako deluje ozadje programa (Arhitektura in metodologija)

Aplikacija **GeoSat Plan** sledi strogi ločitvi med uporabniškim vmesnikom (`app.py`), geodetsko-računskim jedrom in zunanjimi podatkovnimi servisi. Vseh 5 delovnih okolij uporablja skupno območje zanimanja (AOI) in enoten koordinatni podsistem (`geodezija_crs.py`).

### 1. Posnetki, analize in relief (`stac_loader.py`, `gee_engine.py`, `analize.py`, `relief.py`, `map_overlay.py`)
- **Določitev območja zanimanja (AOI):** interaktivni zemljevid s klikom in logaritemskim drsnikom radija (od lokalnega merila do 500 km / 1000 km), risanje poligona/pravokotnika (`folium.plugins.Draw`), ročni vnos koordinat (`D96/TM`, `D48/GK`, `WGS84`, `UTM`), iskanje krajev (**Photon + Nominatim**) ali nalaganje datoteke **GeoJSON** z natančnim rastrskim izrezom (`rioxarray.rio.clip`).
- **Hibridni pogon STAC / GEE:** za lokalna območja do **250 km²** (`STAC_MAX_OPTICAL_KM2 = 250.0`) aplikacija pretaka kalibrirane COG rastre neposredno iz Microsoft Planetary Computer; za večja regionalna ali celinska območja (**> 250 km²**) samodejno ali na zahtevo preklopi na strežniško obdelavo v **Google Earth Engine** (`gee_engine.py`).
- **Spektralne in radarske analize:** 13 standardiziranih produktov (**NDVI**, **EVI**, **SAVI**, **NDMI**, **NDRE**, **NDWI**, **MNDWI**, **NDSI** s snežno mejo in zaznavo proglacialnih jezer, **NDBI**, **BSI**, **NBR**, **BAI**, **LST [°C]**), brezoblačni mediani mozaiki, spektralni podpis točke (`490–2190 nm`), hitra 4-razredna raba tal (`ha` in `%`), za **Sentinel-1 SAR** pa dinamična maska vodnih površin/poplav (`VV < prag [dB]`).
- **Analiza reliefa (`relief.py`):** iz Copernicus DEM GLO-30 izračuna naklon (slope), ekspozicijo (aspect), senčeni relief (hillshade) in vzdolžni višinsko-indeksni profil **A → B**.

### 2. Časovne vrste in nesreče (`casovne_vrste.py`, `nesrece.py`)
- **Vzporedna obdelava časovnih vrst:** 4-nitno pretakanje (`ThreadPoolExecutor`) z ločevanjem arhivskih vizualnih posnetkov pred letom 1990 od radiometrično zanesljive osnove ($\ge 1990$) za kvantitativne trende in izračun sprememb.
- **Zaznava sprememb ($\Delta = t_2 - t_1$):** natančna pikselska poravnava (`rioxarray.reproject_match`), primerjava izbranih datumov $t_1$ in $t_2$, interaktivni drsnik **Prej / Potem** (Leaflet 1.9.4), vizualni **Timelapse (GIF)** z možnostjo ročnega izločanja posameznih sličic ter večsenzorska fuzija (**Landsat + Sentinel-2**).
- **Hitra ocena naravnih nesreč (`nesrece.py`):** namenski delovni tokovi za **poplave** (Sentinel-1 SAR razlika povratnega sipa), **požare** (`dNBR` po klasifikaciji USGS) in **vetrolom / krčenje gozdov** ($\Delta\text{NDVI}$) s preračunom prizadetih površin v hektarjih.

### 3. Kartografija (`kartografija.py`)
- **QGIS-u podoben urejevalnik tiskalnih kart:** neposreden prenos katerega koli aktivnega sloja iz okolij 1, 2 ali 5 (vključno s sloji GEE) v pripravo za tisk pri **300 DPI** (izvoz v **PDF** in **PNG**).
- **Geodetski elementi karte:** metrična koordinatna mreža (`D96/TM` ali lokalni `UTM`), grafično merilo, 6 slogov oznake severa, dinamična barvna legenda, pregledna vstavna karta (locator map), nalaganje lastnih simbolov ter prosto X/Y pozicioniranje kartografskih elementov.

### 4. GNSS planiranje (`gnss_plan.py`, `gnss_ephemerides.py`)
Modul je zasnovan kot celovito orodje za pripravo geodetske terenske izmere GNSS in naknadno obdelavo (post-processing):
- **Propagacija tirnic SGP4 in topocentrična geometrija:** iz tekočih elementov **CelesTrak / NORAD GP TLE** (`GPS`, `GLONASS`, `Galileo`, `BeiDou`) knjižnica `sgp4` izračuna položaje satelitov v TEME/ECEF ter jih preslika v lokalni topocentrični sistem **ENU** glede na izbrano točko in višino antene (ob nedosegljivosti omrežja služi nominalni Walkerjev model kot rezerva).
- **Matrika geometrije in faktorji DOP:** za vsako epoho in vidne satelite nad masko zakritja se sestavi matrika smernih kosinusov $\mathbf{H}$ (enotski vektorji satelitov v ENU ter stolpec enic za odmik ure sprejemnika) in kofaktorska matrika $\mathbf{Q} = (\mathbf{H}^T \mathbf{H})^{-1}$, iz katere se neposredno izračunajo **HDOP**, **VDOP**, **PDOP** in **GDOP** za 24-urno obdobje (z zaznavanjem izpadov pri $< 4$ satelitih) ter optimalno časovno okno meritve.
- **Večvirni 3D model ovir in žarkovna analiza (ray-casting) po 360°:**
  1. **Stavbe (`5 m` mreža):** vektorski tlorisi stavb iz **OpenStreetMap Overpass API** z dejanskimi višinami (`height`, `building:levels` ali tipom objekta) v radiju `380 m` in ločeno obravnavo bližnjega polja (`35 m`). Uporaba dejanskih tlorisov preprečuje napačno označevanje cest, trgov in stadionov kot ovir.
  2. **Vegetacija (`10 m`):** drevesna pokrovnost iz **ESA WorldCover 10 m** (razred `10`) v kombinaciji s Sentinel-2 indeksi, kar preprečuje napačno klasifikacijo travnikov kot gozda.
  3. **Topografski horizont (`30 m`):** profil okoliškega reliefa iz **Copernicus DEM GLO-30** do oddaljenosti **$\pm 5\text{ km}$**.
  4. **Izračun SVF in iskanje odprte točke:** žarkovna analiza v **72 azimutnih sektorjih po $5^\circ$** določi efektivni kot zakritja $\alpha(\text{Az})$ v vsaki smeri, izračuna **Sky View Factor (SVF)**, oceni tveganje za večpotje (*multipath*), izdela karto odprtega neba (*Open-Sky*) v obsegu **$\pm 1.4\text{ km}$** ter samodejno poišče **najbližjo odprto točko** za postavitev GNSS sprejemnika.
- **Vesoljsko vreme in prenos uradnih produktov (`gnss_ephemerides.py`):** sprotno preverjanje geomagnetnega indeksa **$K_p$ (NOAA SWPC)** ter večdnevni prenos uradnih GNSS produktov za naknadno obdelavo (**CODE**, **ESOC**, **IGS**, **GFZ**, **BKG/CDDIS/SOPAC/WHU**: `BRDC v2/v3`, `SP3 ULT/RAP/FIN`, `CLK`, `ERP`, `DCB/OSB`, `IONEX`, `ANTEX`), **IERS EOM (`ITRF → ICRF`)** s korakom `150 s / 300 s / 900 s / 3600 s`, slovenskega kvazigeoida **`SLO_VRP2016/Koper`** (`GEM`, `GRD/GRI`, `XYZ`) in troposferskega modela **`GPT3`** z enokliknimi geodetskimi predlogami in izvozom v ZIP.
- **Večtočkovno načrtovanje in 3D tahimetrična optična vidnost (`analyze_multipoint_gnss_and_los`, `compute_3d_tachymetry_los`):** preklop na način **`Več točk / Območje izmere (GNSS + tahimeter)`** omogoča hkratno razvrstitev več kandidatk (`T1..Tn`, s klikom na zemljevid, generatorjem mreže v narisanem poligonu ali uvozom koordinat) na skupni 3D mreži ovir, izračun 3D optične vidnosti (*Line-of-Sight*, korak `2 m`, ukrivljenost Zemlje in refrakcija `k = 0,13`) med vsemi pari točk, preverjanje povezanosti poligonske mreže, priporočila ekscentričnih GNSS navezav za tahimeter ter **polno 4-zavično analizo za vsako posamezno točko** (združena in posamezna karta odprtega neba, animirani Skyplot, 24-urni DOP grafi z izvozom `TXT/CSV/JSON` ter prenos uradnih GNSS produktov).

### 5. AI pomočnik (`ai_pomocnik.py`)
AI pomočnik deluje po **strogo ločenem 3-stopenjskem determinističnem postopku**, ki preprečuje haluciniranje številčnih podatkov:
1. **Stopenjsko usmerjanje (Router):** jezikovni model (**Google Gemini** — prednostna veriga `gemini-4-hydrogen` → `gemini-3.8-flash` → `gemini-3.6-flash` s samodejnim preklopom med brezplačnim in plačljivim ključem ter zaščito pred predčasnim odrezom odgovora pri `maxOutputTokens = 8192`) razčleni naravno-jezikovno vprašanje v strukturiran izvedbeni načrt (lokacija, senzorji, časovno okno, analitični modul). Brez API ključa deluje vgrajeni lokalni razčlenjevalnik.
2. **Deterministični izračun v Pythonu:** vsi dejanski izračuni (STAC, GEE, spektralni indeksi, $\Delta$ karte, DEM, GNSS SGP4/DOP/SVF, prenos efemerid) se izvedejo izključno v determinističnih Python modulih. Model nikoli ne izmišlja površin, indeksov, koordinat ali datumov.
3. **Strokovna interpretacija in ponovljivost (*Zero-LLM Replay*):** jezikovni model prejme preverjen JSON povzetek izračunanih metrik in pripravi strokovno poročilo, pri čemer se parametri izvedbe shranijo (`replay_spec`), kar omogoča kasnejšo ponovno vizualizacijo kart in grafov brez ponovnega klica LLM.
- **Terenska validacija fotografij (EXIF Ground-Truthing):** pri nalaganju terenskih fotografij (`JPG`, `PNG`, `WEBP`, `HEIC/HEIF` preko `Pillow` + `pillow-heif`) sistem samodejno prebere GPS koordinate iz EXIF pod-IFD (`0x8825`), azimut kompasa (EXIF/XMP), višino in datum, pretvori lokacijo v **D96/TM**, pridobi dejanske satelitske podatke za to točko (**Sentinel-2**, **ESA WorldCover 10 m**, **Copernicus DEM**) ter omogoči neposreden skok z istimi koordinatami v modul **GNSS planiranje**.

---

## Geodetska in radiometrična natančnost

| Lastnost | Implementacija v kodi |
|---|---|
| **Koordinatni sistemi (CRS)** | `EPSG:3794` (D96/TM v Sloveniji), `EPSG:3912` (D48/GK za vnos/pretvorbo točk), `EPSG:4326` (WGS84, strogi vrstni red `(lon, lat)`), samodejni globalni `WGS 84 / UTM` (`EPSG:326xx` / `327xx`), polarni stereografski projekciji `EPSG:3413` ($\varphi \ge 70^\circ$) in `EPSG:3031` ($\varphi \le -65^\circ$) |
| **Sentinel-2 L2A kalibracija** | Samodejno zaznavanje ESA Processing Baseline `>= 04.00`: $\rho = (\text{DN} - 1000) / 10000$, sicer $\text{DN} / 10000$, omejeno na $[0, 1]$ (`float32`); oblačna maska `SCL` izloča razrede `{0, 1, 3, 8, 9, 10}` |
| **Landsat C2 L2 kalibracija** | Optična odbojnost: $\rho = \text{DN} \times 0.0000275 - 0.2$; termalna temperatura površja: $\text{LST} = \text{DN} \times 0.00341802 + 149.0 - 273.15\ [^\circ\text{C}]$; bitna maska `QA_PIXEL` (`(qa & 0b11110) != 0` in fill bit 0) ter izločanje Landsat 7 SLC-off |
| **MODIS 11A2 LST & 09A1 SR** | Termalna pretvorba `modis-11A2-061`: $\text{LST} = \text{DN} \times 0.02 - 273.15\ [^\circ\text{C}]$ (z maskiranjem polnilnih vrednosti $\le 0$ in $\ge 65535$ v `NaN`); 8-dnevni mozaik odbojnosti `modis-09A1-061` |
| **Sentinel-1 SAR RTC** | Pretvorba linearnega povratnega sipa v decibele: $\sigma^0_{\text{dB}} = 10 \cdot \log_{10}(\max(\text{val}, 10^{-6}))$ (`float32`), razmerje `VV/VH [dB] = VV_dB − VH_dB` |
| **Spektralni indeksi (13 produktov)** | `NDVI`, `EVI`, `SAVI`, `NDMI`, `NDRE` (RedEdge1), `NDWI`, `MNDWI`, `NDSI` (z GLIMS vodno korekcijo in zaznavo proglacialnih jezer), `NDBI`, `BSI`, `NBR`, `BAI`, `LST` |
| **Oblačno robustni RGB razteg** | Skupni (*joint*) razteg naravnih RGB kanalov `compute_joint_rgb_stretch_bounds` / `stretch_natural_rgb_01` na podlagi 2.–96. percentila svetlosti neoblačnih pikslov z enotno gama korekcijo ($\gamma = 1.18$), kar preprečuje barvne odtenke na zimskih in delno oblačnih posnetkih |
| **Rastrski izrez in poravnava** | Natančen izrez po poligonu (`rioxarray.rio.clip`) in 1-na-1 pikselska poravnava za izračun sprememb (`rioxarray.reproject_match`), 1800 px RGBA prekrivala (`EPSG:3857`) za interaktivne zemljevide |

---

## Aktualna struktura repozitorija

```text
.
├── .devcontainer/
│   └── devcontainer.json       # Nastavitev za GitHub Codespaces (samodejna namestitev in zagon)
├── .streamlit/
│   ├── config.toml             # Svetla kartografska tema uporabniškega vmesnika
│   └── secrets.toml.example    # Predloga za konfiguracijo ključev (st.secrets)
├── app.py                      # Glavna Streamlit aplikacija s 5 delovnimi okolji
├── geodezija_crs.py            # CRS pretvorbe (D96/TM, D48/GK, WGS84, auto-UTM, polar), AOI, rio.clip, GeoTIFF
├── stac_loader.py              # Planetary Computer STAC & COG nalaganje (S2, Landsat, S1, MODIS, DEM) in RGB razteg
├── gee_engine.py               # Strežniška obdelava velikih območij (> 250 km²) preko Google Earth Engine
├── analize.py                  # Oblačne maske (SCL/QA_PIXEL), 13 spektralnih indeksov, LST, NDSI, SAR vodna maska
├── casovne_vrste.py            # 4-nitne vzporedne časovne vrste, Timelapse GIF, mediani mozaiki in Δ spremembe
├── relief.py                   # Copernicus DEM GLO-30 analiza reliefa (naklon, ekspozicija, senčenje, profil A→B)
├── nesrece.py                  # Hitra analiza naravnih nesreč (poplave SAR, požari dNBR, vetrolom ΔNDVI)
├── kartografija.py             # Tiskalna kartografija do 300 DPI (PDF/PNG), prosti X/Y urejevalnik, mreža, merilo
├── map_overlay.py              # 1800 px RGBA prekrivala in interaktivni Leaflet/Folium zemljevidi (vključno s Prej/Potem)
├── gnss_plan.py                # GNSS planiranje: CelesTrak SGP4, DOP, 3D ovire (LiDAR + OSM + Meta + WorldCover + DEM), SVF, NOAA Kp
├── gnss_ephemerides.py         # Prenos uradnih GNSS produktov (SP3/CLK/ERP/IONEX/ANTEX), IERS EOM, SLO_VRP2016, GPT3
├── lidar_gurs.py               # Samodejni prenos ARSO/GURS LiDAR (.laz, D96/TM) + 2 m DMR/DMP/nDSM in sloj sprememb
├── arso_lidar_blocks_d96.json.gz # Indeks vseh 21.268 slovenskih 1×1 km listov D96/TM -> blok b_XX (ARSO LiDAR)
├── ai_pomocnik.py              # 3-stopenjski AI pomočnik (Gemini API + lokalni parser), zero-LLM replay, EXIF Ground-Truthing
├── projekti.py                 # Shranjevanje uporabniških projektov, kartografskih predlog in AI pogovorov
├── auth.py                     # Uporabniška prijava, profili in podpisane 30-dnevne seje
├── github_sync.py              # Izbirna oblačna sinhronizacija uporabniških podatkov v GitHub repozitorij
├── i18n.py                     # Dvojezični slovar uporabniškega vmesnika (SL / EN)
├── sky_photo.py                # Samodejna segmentacija neba/ovir iz 360° ribjega oka, 2:1 panoram in terenskih fotografij (SVF + RMSE/MAE)
├── rinex_validation.py         # Empirična validacija napovedi GNSS proti dejanskim meritvam RINEX 2/3/4 (SP3 Lagrange, TP/TN/FP/FN, PDOP)
├── geodetic_network.py         # Avtomatska zasnova geodetske mreže okoli objekta (OSM / GURS DOF GrabCut) in 2D izravnava Qxx z elipsami pogreškov
├── report_generator.py         # 1-klik generator geodetskega elaborata (.html za A4 tisk/PDF z vgrajenimi SVG grafi ter .md povzetek)
├── pdf_elaborat.py             # Dinamični izvoznik A4 PDF geodetskega elaborata (fpdf2 + DejaVuSans Unicode + Matplotlib grafi)
├── field_conditions.py         # Bližina stalnih postaj SIGNAL (16 postaj), NOAA SWPC Kp indeks, Open-Meteo vreme in Go/No-Go pripravljenost
├── network_export.py           # Čisti Python izvoz geodetskih mrež v CAD DXF R12 (D96/TM + elipse Qxx), Leica/Trimble CSV, KML 2.2 in ZIP
├── scene_3d.py                 # Interaktivni 3D Plotly WebGL prikaz GNSS stojišča, združenih 3D stavb/krošenj in LOS/NLOS žarkov satelitov
├── ocean_air.py                # Spremljanje morja (SST, valovanje, tokovi, Sentinel-3, SMOS/SMAP) in zraka (CAMS Europe + Sentinel-5P TROPOMI)
├── ortho_ml.py                 # Strojno učenje (RandomForest) na ortofotu 0,25 m za zaznavo dodatnih stavb/dreves + S2 posodobitev sprememb
├── test_step1.py               # Osnovni validacijski testi za geodetsko jedro in nalaganje
├── packages.txt                # Sistemski Debian paketi (GDAL, PROJ, GEOS, pisave) za Streamlit Community Cloud
├── requirements.txt            # Python odvisnosti
├── CHANGELOG.md                # Kronološki dnevnik razvoja platforme
└── README.md                   # Dokumentacija platforme
```

---

## Lokalni zagon in objava na Streamlit Community Cloud

### 1. Lokalni zagon

Zahtevan je **Python 3.11+**. Na sistemu Linux/macOS (ali v WSL) so za knjižnice `rasterio`/`pyproj`/`shapely` priporočeni sistemski paketi iz [`packages.txt`](packages.txt).

```bash
git clone https://github.com/zanlesnik13-cpu/Daljinsko-zaznavanje.git
cd Daljinsko-zaznavanje

python -m venv .venv

# Linux / macOS:
source .venv/bin/activate
# Windows (PowerShell):
# .venv\Scripts\Activate.ps1

pip install -r requirements.txt
streamlit run app.py
```

Za lokalno uporabo opcijskih zunanjih servisov (Gemini, GEE, GitHub sinhronizacija, NASA CDDIS) kopirajte predlogo `.streamlit/secrets.toml.example` v `.streamlit/secrets.toml` (datoteka je v `.gitignore` in se ne pošilja v Git).

### 2. Objava na Streamlit Community Cloud

1. Povežite ta GitHub repozitorij na [share.streamlit.io](https://share.streamlit.io) z glavno datoteko **`app.py`**.
2. Streamlit Community Cloud samodejno namesti Python odvisnosti iz `requirements.txt` ter sistemske knjižnice (GDAL/PROJ/GEOS/pisave) iz `packages.txt`.
3. V **App Settings → Secrets** po potrebi dodajte izbirne ključe po spodnji predlogi (aplikacija deluje tudi brez njih za vse lokalne STAC/DEM/GNSS analize):

```toml
# Izbirno: Google Gemini API za AI pomočnika (podpira samodejni preklop Free -> Paid)
GEMINI_API_KEY_FREE = ""
GEMINI_API_KEY_PAID = ""
# Ali enojni ključ:
# GEMINI_API_KEY = ""

# Izbirno: Google Earth Engine za velika regionalna območja (> 250 km²)
GEE_PROJECT_ID = ""
GEE_SERVICE_ACCOUNT_JSON = '''{"type":"service_account", ...}'''

# Izbirno: GitHub oblačna sinhronizacija uporabniških profilov, projektov in AI pogovorov
GITHUB_TOKEN = ""
GITHUB_REPO = "zanlesnik13-cpu/Daljinsko-zaznavanje"
GITHUB_BRANCH = "main"

# Izbirno: podpisovanje 30-dnevne prijavne seje in dostop do NASA CDDIS GNSS arhiva
DZ_SESSION_SECRET = ""
NASA_EARTHDATA_TOKEN = ""

# Izbirno: Planet Labs API ključ za PlanetScope (3 m / PSScene) in Planet Basemaps
# (100 % opcijsko — brez ključa nemoteno delujejo vsi brezplačni senzorji)
PLANET_API_KEY = ""
```

#### Opcijski vir: PlanetScope (3 m) za akademsko uporabo
Platforma **GeoSat Plan** podpira opcijski modul `planet_api.py` za posnetke **PlanetScope (`PSScene`, 3 m)** in **Planet Basemaps**:
- **Brez ključa:** aplikacija samodejno uporablja vse brezplačne vire (`Sentinel-2 L2A`, `Landsat C2 L2`, `Sentinel-1 SAR`, `MODIS`, `GURS DOF 0,25 m`, `Esri`) brez napak ali dodatnih klicev.
- **Z API ključem:** ključ nastavite kot `PLANET_API_KEY` v `.streamlit/secrets.toml` (lokalno, prezrto v `.gitignore`), v **Streamlit Community Cloud → App Settings → Secrets** ali začasno v stranski vrstici pod **🛰️ PlanetScope (3 m) — opcijsko**.
- **Akademski dostop:** študenti, raziskovalci in fakultete lahko zaprosijo za brezplačen račun prek programa **[Planet Education & Research Program](https://www.planet.com/markets/education-and-research/)**.
- **Varčna raba pomnilnika (1 GB RAM):** za prikaz na zemljevidu se uporablja pretočni sloj `tiles.planet.com` (XYZ), za izračun **RGB / False-Color / NDVI / NDWI** pa oknjeni prenos izreza po AOI (`rasterio`, največ `768×768 px`).

#### Terenski AR SkyView → pisarniška GNSS analiza (`ar_skyview.py`)
V delovnem prostoru **4 (`GNSS planiranje`) → `📱 Terenski AR SkyView (kamera v živo)`** lahko na terenu v živo:
1. Usmerite telefon proti nebu (ali vrtite pogled z miško na računalniku) in preverite položaje satelitov GNSS ter živo rdečo/rumeno masko ovir z 3D ENU senzorskim sledenjem brez gimbal locka.
2. Zaženete **`🎯 360° zajem`** (vodeni 360° obroč po 6 ali 8 sektorjih s ciljnimi krogi, usmerjevalnimi puščicami in samodejnim zaklepom po `0,9 s`) za takojšnjo sestavo 360° panorame, polarnega Skyplota in 360° maske ovir, z možnostjo ogleda v **`🌐 Interaktivnem 360° pogledu s sateliti`**, izvoza prenosljivega paketa **`📦 Prenesi 360° terenski paket (.zip)`** (za takojšen uvoz na računalniku v `Ena točka` brez ponovnega sestavljanja) ali 1-klik prenosa v polno GNSS analizo.
3. Zajemete posamezen par slik (**`📸`**): čisto fotografijo (`clean.jpg`) za segmentacijo ovir in dokumentacijsko AR sliko (`ar.jpg`) z vodnim žigom in telemetrijo (`D96/TM`, `WGS84`, azimut, naklon, SVF), ali posnamete lokalni AR video (**`🎥 Snemaj AR video`** v predalu `⚙️`).
4. V galeriji **`🗂️ Shranjeni terenski zajemi (za delo v pisarni)`** (omejeno na `20` zajemov na profil/sejo) prenesete **`.zip`** z `telemetry.csv` ali z enim klikom (**`🔬 Odpri izbrane zajeme v pisarniški GNSS analizi (Ena točka)`**) prenesete čiste slike skupaj z zajetimi `lat`, `lon`, `azimuth_deg`, `pitch_deg` in `hfov_deg` neposredno v `sky_photo.py` analizo.

---

## Dnevnik sprememb

Podroben kronološki pregled razvoja platforme po datumih, kategorijah in prizadetih modulih je na voljo v datoteki **[`CHANGELOG.md`](CHANGELOG.md)**.

---

## Implementirane nadgradnje za magistrsko nalogo

- **✅ GURS LiDAR (DMR/DMP 2 m nDSM) in dinamična zaznava sprememb:** podpora za slovensko aerolasersko skeniranje (samodejni prenos `evode.gov.si` / GURS WCS / ARSO `.laz` + ročni uvoz `.las`/`.laz`/`.tif`) ter samodejno združevanje z ažurnimi OSM stavbami (novogradnje) in Sentinel-2 (poseki).
- **✅ Visokoločljivostni ortofoto (GURS DOF 0,25 m):** integracija državnega ortofota Slovenije kot neposredne kartografske podlage v vseh Leaflet zemljevidih platforme.
- **✅ Večtočkovno GNSS planiranje, 3-stopenjska tahimetrična vidnost in načrtovalnik navezave (`G1 + G2 + P1`):** hkratno načrtovanje več stojišč (`T1..Tn`) s 3-stopenjsko 3D optično vidnostjo (`🟢 Vidno`, `🟡 Pogojno pod krošnjami`, `🔴 Zakrito` zaradi stavb/reliefa z upoštevanjem ukrivljenosti Zemlje), samodejnim načrtovalnikom odprtega GNSS para (**`G1` stojišče + `G2` orientacija** na bazi `35–250 m` ter opcijske poligonske točke **`P1`**) in popolno 4-zavihkovo analizo za vsako posamezno stojišče.
- **✅ Avtomatizirana segmentacija maske neba iz 360° in terenskih fotografij (`sky_photo.py`):** vsevremenska segmentacija neba/ovir iz **360° dvojnega ribjega oka (Dual-Fisheye s samodejno izbiro nebesne polovice)**, 360° ribjega oka, 2:1 panoram, enojnih telefonskih fotografij ter **več prekrivajočih fotografij okrog obzorja** (2D vizualno sestavljanje z valjno projekcijo, samodejnim branjem goriščne razdalje EXIF vključno z ultra-širokokotnim `0,5×` objektivom, povprečenjem EXIF GPS koordinat, izrisom orientacijskih stožcev `#1, #2, …` na zemljevidu z ročnim popravkom azimuta ter filtriranjem šivnih špic), neposreden izris SGP4 satelitskih tirnic čez polarno fotografijo neba (načina *Samo fotografija* in *Združeno* s prednostjo terenski fotografiji), kvantitativna primerjava z 3D satelitskim/LiDAR modelom (`MAE`, `RMSE`, $\Delta\text{SVF}$) ter integracija v AI Ground-Truthing.
- **✅ Empirična validacija napovedi GNSS z dejanskimi meritvami RINEX + `C/N0` + `MP1` večpotnost + občutljivost kota odseka + primerjava stojišč (`rinex_validation.py`, Zavihek 4):** pretočni uvoz opazovalnih datotek **RINEX 2/3/4** (`.obs`, `.24o`/`.25o`/`.26o`, `.rnx`, `.gz`, `.zip`), samodejni prenos zgodovinskih **SP3** orbit z 9. stopnjo Lagrangeove interpolacije (ali nadomestnim SGP4 TLE), samodejna gradnja 3D modela ovir (+ opcijska fotografija neba) na lokaciji `APPROX POSITION XYZ`, 4-barvni validacijski Skyplot in Ganttova matrika (`TP`/`TN`/`FP`/`FN`), primerjava števila satelitov in **PDOP** (RMSE/MAE), **analiza jakosti signala `C/N0` (SNR)** s polarnim `C/N0` Skyplotom, **dvofrekvenčna analiza kodne večpotnosti (`MP1`)** z razbijanjem na zvezne loke in detekcijo zdrsov faze (`> 5 m`), polarnim `|MP1|` Skyplotom (`YlOrRd`), 3-consko RMS statistiko in azimutnim profilom, **vektorizirana analiza občutljivosti kota odseka (`5°–30°`)**, **primerjalna analiza več stojišč (do 12 scenarijev)** z grupiranim Plotly grafom, hrambo v JSON ter izvozom tabel v **CSV** in **LaTeX (`booktabs`, `.tex`)** za magistrsko nalogo, ter integracija v **Geodetski elaborat** in AI Pomočnika.
- **✅ Avtomatska zasnova geodetske mreže okoli objekta in $Q_{xx}$ izravnava (`geodetic_network.py`, Delovni prostor 4 → `Več točk`):** 1-klik zaznava tlorisa objekta iz **OSM** ali s segmentacijo **GURS DOF 0,25 m / Esri** (`cv2.grabCut`), 2D Gauss-Markovova izravnava hibridne GNSS + tahimetrične mreže ($Q_{xx} = (A^T P A)^{-1}$, elipse pogreškov $a, b, \theta$ za $1\sigma$ in $95\%$, $m_p$, prostostne stopnje $f$), iterativna optimizacija kompaktne geometrije za $\ge 2$-vizurno pokritost oglišč objekta, prikaz rotiranih 95 % elips pogreškov s prilagodljivim merilom (`100–1000×`) in preklopno **SVF masko ovir** na ortofotu, urejanje koordinat s takojšnjo ponovno izravnavo $Q_{xx}$, seznam poligonskih vizur ter neposredna 4-zavihkova GNSS analiza (karta ovir, animirani Skyplot, 24-urni DOP grafi in prenos produktov) za vse točke mreže.
- **✅ 1-klik `Geodetski elaborat` (nativni A4 PDF + HTML + Markdown, `pdf_elaborat.py` & `report_generator.py`):** dinamični izvoznik celotnega tehničnega poročila v **nativni A4 PDF (`fpdf2` + `DejaVuSans` Unicode `č, š, ž, °, ±, σ, Δ` + `150 DPI` Matplotlib grafikoni)**, **HTML (A4 tisk / PDF z SVG grafi)** in **Markdown (`.md`)**; PDF generator samodejno vključi samo dejansko opravljene analize (z možnostjo izbire poglavij: stojišče `D96/TM` + `WGS84`, terenski pogoji `SIGNAL`/`Kp`/vreme, 3D model ovir + polarni Skyplot, 24-urni graf `PDOP`/sateliti + Top 3 okna, RINEX validacija, `C/N0`, `MP1` večpotnost, občutljivost kota odseka, primerjava več stojišč, `Qxx` geodetska mreža ter samodejni zaključek).
- **📡 Terenski pogoji (`SIGNAL`, `NOAA Kp`, `Open-Meteo`) + 🗓️ Optimalni termini izmere (Top 3) in izvoz koledarja (`.ics`) (`field_conditions.py`):** samodejni izračun geodetskih razdalj in azimutov do 16 slovenskih stalnih GNSS postaj `SIGNAL` (z opcijskim slojem v `LayerControl`), 24-urni opazovani + 3-dnevni napovedani geomagnetni `Kp` indeks (`NOAA SWPC`), lokalna vremenska napoved (`Open-Meteo`), *a priori* ocene RTK/VRS (`σ_HZ / σ_V`), semafor pripravljenosti (`🟢 / 🟡 / 🔴`), **avtomatski iskalnik Top 3 neprekrivajočih se optimalnih terminov izmere** (`30–180 min`, združena ocena PDOP + sateliti + vreme + Kp + opozorila `avoid_intervals` + zeleni pas na 24h DOP grafu) ter 1-klik izvoz dogodka v **RFC 5545 koledar (`.ics`)** z UTC časom, `GEO` lokacijo, koordinatami `D96/TM` in 30-minutnim opomnikom `VALARM`.
- **📐 Izvoz geodetske mreže za CAD in terenski kontroler (`network_export.py`, Delovni prostor 4 → `Več točk` & `Qxx` mreža):** čisti Python izvoz v **ASCII DXF R12 (`AC1009`)** v metričnih koordinatah **`D96/TM (EPSG:3794)`** s 7 poimenovanimi CAD sloji (`OBJEKT_TLORIS`, `TOCKE_GNSS`, `TOCKE_TAHIMETER`, `VIZURE_VIDNE`, `VIZURE_KROSNJE`, `ELIPSE_POGRESKOV`, `NAPISI`) in merilno povečanimi 2D $Q_{xx}$ elipsami pogreškov (`200× / 500× / 1000×`), **Leica Captivate / Trimble Access / Excel CSV** (`UTF-8 BOM`, ločilo `,` ali `;`), **KML 2.2** (`WGS84`) za terensko navigacijo ter **1-klik `.zip` paket**.
- **🧊 Interaktivni 3D prikaz stojišča, ovir in satelitskih žarkov (`scene_3d.py`, Delovni prostor 4 → `Ena točka` → Zavihek 2):** 60 FPS Plotly WebGL 3D ENU scena (`±120 m`, razmerje osi `1:1:1`) z združenimi 3D mrežami (`go.Mesh3d`) stavb in krošenj dreves (ter nadomestno 3D cilindrično masko horizonta `R = 60 m` za način fotografije neba), kompasnim obročem `N/E/S/W`, časovnim drsnikom (`00:00–23:45`), ločenim izrisom vidnih (`LOS`) in zakritih (`NLOS`) žarkov ter izvozom PNG v visoki ločljivosti (`scale=2`).
- **🌊 Morje in 🌫️ onesnaženost zraka (`ocean_air.py`, Delovni prostor 1):** 100 % brezplačen spremljevalnik kakovosti zraka (**Copernicus CAMS Europe** prek Open-Meteo: $\text{PM}_{2.5}, \text{PM}_{10}, \text{NO}_2, \text{O}_3, \text{SO}_2, \text{CO}, \text{EAQI}$ + **Sentinel-5P TROPOMI** STAC prehodi) in morskih razmer (**Open-Meteo Marine**: temperatura morja `SST`, višina/perioda valov, morski tokovi + **Sentinel-3 SLSTR/OLCI** STAC prehodi, **Landsat `ST_B10`** pretvorba v `°C` za 100 m obalno SST, referenčna opomba o slanosti `SMOS/SMAP` ter 1-klik skok na slovensko obalo — Piran).
- **✅ Strojno učenje (ML) na ortofotu `0,25 m` + časovna posodobitev s Sentinel-2 (`ortho_ml.py`, Delovni prostor 4):** samonadzorovano učenje v prizoru (`RandomForestClassifier` na 12 barvnih/teksturnih značilnostih) na **GURS DOF 0,25 m** / **Esri** ortofotu zazna nemapirane stavbe in natančneje loči 3D krošnje dreves od ravnih travnikov, najnovejši brezoblačni **Sentinel-2 (10 m)** pa sproti posodobi 3D model ovir ob svežih posekih (`tree_h → 0`) in novogradnjah (`+8,5 m`) s preklopnim slojem v `LayerControl`.
