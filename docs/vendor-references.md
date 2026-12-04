# Vendor reference documents

Documents this project's data was checked against. None is committed to the repository:
they are the vendors' copyrighted manuals, freely downloadable but not redistributable, so
what is recorded here is the exact identity of the copy used - enough to fetch the same
document and to notice when the vendor replaces it.

## ZIMO MS/MN decoder instruction manual (English)

- URL: https://www.zimo.at/web2010/documents/MS-MN-Decoders_EN.pdf
- Retrieved: 2026-08-12
- SHA256: 9e63a0b607d47d3ee34078e5b7af6873a79bbabe2e5813d8e3656711e93725da
- Pages: 100. Covers the MS450P22 on this bench by name.
- Local copy: `~/Developer/Personal/reference/ZIMO-MS-MN-Decoders_EN.pdf` (not in git)

What the catalog was verified against, with pages:

| claim | page |
| --- | --- |
| CV17+18 pair range 1-10239, defaults 192/128 (CV18 full byte is correct) | 31 |
| CV265 selects the locomotive type from a sound collection | 28 |
| CV144: MS = confirmation jingle (bit 4); MN >= v5.7.0 flashes lights | 29 |
| CV29 bit table, incl. bit 4 gating CVs 67-94 | 29, 31 |
| CV7/65 version read-only; CV8 = 145, hard reset by writing 8 | 30 |
| CV250 decoder type, CV251-253 serial, read-only | 29 |
| CV10 on MS = Motorola subsequent addresses 0-3 (MX meaning differs) | 29 |
| CV9, CV56, CV147-149 regulation semantics | 34 |
| CV125-132 effect codes carry lighting, smoke (72/80) and uncoupler effects | 47 |
| Smoke system: CV133, CV137-139, CV351/352/355, CV353 | 47-49 |

## PIKO SmartDecoder XP 5.1 Sound - short manual for the 52388 SM41

- URL: https://www.piko-shop.de/is.php?id=49003
- Document: 52388-90-7001_2025
- Retrieved: 2026-12-04 (read online)
- SHA256: not recorded - no copy has been saved; record it with the first local copy
- Pages: not recorded. Covers the decoder in the PIKO 52388 SM41 on this bench by name.
- Local copy: none yet

## PIKO decoder firmware release notes

- URL: https://www.piko-shop.de/en/seite/decoder-firmware-122.html
- Retrieved: 2026-12-04 (a web page, not a file: it changes with every release, so there is
  no hash to hold it to - the release it was read at is 1.21.0, dated 2026-07-29)
- Local copy: none

## PIKO SmartDecoder XP 5.1 Sound - detailed manual

- URL: https://www.piko-shop.de/is.php?id=31761
- Retrieved: 2026-12-04 (read online)
- SHA256: not recorded - no copy has been saved; record it with the first local copy
- Pages: not recorded
- Local copy: none yet

Nothing in the catalog rests on the three PIKO documents: there is no PIKO overlay, and
the NMRA-standard entries a PIKO is shown were checked against the standard, not against
PIKO. They are recorded because they are the source a PIKO overlay must be built from if
one is built (docs/superpowers/specs/2026-12-04-multi-manufacturer-decoders.md, "Amended
2026-12-04") - these and not JMRI's definitions, which stop one firmware short of the
decoder on the bench. What was read in them, none of it yet measured here except where
the last column says so:

| claim | document | bench |
| --- | --- | --- |
| CV7 holds the second digit of the firmware version: CV7 = 21 is firmware 1.21 | release notes | CV7 read 21 |
| Factory values CV3 = 200, CV4 = 80 | short manual | read 150 / 150, once each - unconfirmed, re-read needed |
| CV251 is documented for the G-scale decoders only and is absent from the H0 CV table | detailed manual | not measured |
| CV53 soft-start ramp; CV156 key that switches the accel/brake delay off; CV157 shunting-gear key | short manual | not measured |
| Firmware 1.21 added a decoder lock through CV15/CV16 | release notes | not measured, and never to be written |
