# Morgonrapport som privat podd

Varje morgon lägger den schemalagda morgonrapporten texten i `inbox/ÅÅÅÅ-MM-DD.md`.
En GitHub Action (`.github/workflows/podd.yml`) gör om texten till MP3 med Azure Speech
(röst `sv-SE-SofieNeural`, gratisnivån F0), lägger ljudet och `feed.xml` på grenen
`gh-pages` och tar bort avsnitt äldre än 7 dagar.

Flöde: https://pettermiller.github.io/morgonrapport/feed.xml

Hemligheter i repot (Settings > Secrets and variables > Actions):
`AZURE_SPEECH_KEY` och `AZURE_SPEECH_REGION` (`swedencentral`).

Senaste körningens logg: `last-run.txt` på grenen `gh-pages`.

Rapporttexterna sparas också på `gh-pages` (`rapporter/ÅÅÅÅ-MM-DD.md` och `senaste.md`). Nästa morgons rapport läser `senaste.md` så att den inte upprepar samma nyheter.

## Uttal

Engelska namn och ord (Fortinet, Cisco, ransomware ...) uttalas via lexikonet `scripts/uttal.tsv`. Lägg till en rad `ord<TAB>svensk ljudstavning` när rösten säger något fel.
