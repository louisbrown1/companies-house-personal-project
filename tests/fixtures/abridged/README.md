# Abridged accounts regression sources

`hatchster-2025.json.gz` contains OCR boxes from Hatchster Limited, company 05698103, accounts ended 30 April 2025 (filed 13 February 2026). PDF SHA-256: `fdfe1a2f7309e0608f37784ed682333761c1d170a8f74e0fb0a734f8eb0aefb9`.

`unit-0.png` and `unit-1.png` are the two currency headers on PDF page 3. `unit-2.png` is the confident reference on PDF page 11. Negative images contain a euro symbol and letters/digits generated for rejection checks. The conservative comparator deliberately leaves the second uncertain pound glyph unresolved.

These fixtures exercise generic source/scope/unit validation. Production rules contain no issuer names, registration numbers, fixed statement pages or expected amounts.
