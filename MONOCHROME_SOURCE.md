# Monochrome classifier source and attribution

LOOTIX uses an independent lookup adapter around the public, precomputed
Telegram gift monochrome pair catalogue from:

- Project: https://github.com/Misha20062006/giftfinder
- Source files: giftfinder/monochrome.py and giftfinder/monochrome_pairs.json
- Data version: 2026-11-01
- Published coverage: 7,940 model images, 80 backdrops, 2,650 matched models,
  and 28,278 accepted model/backdrop pairs across 124 collections.
- Source repository licence: UNLICENSE (public-domain dedication).

The catalogue's published method is conservative foreground-colour matching.
It is an approximation, not an official Telegram attribute. LOOTIX does not
copy the GiftFinder application or its UI. Unknown/new models remain UNKNOWN
until the catalogue is updated; they are not guessed to be monochrome.

The original project's source and licence remain at the URLs above.
