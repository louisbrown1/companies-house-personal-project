# How files reach an underwriting report

Start with the feature you want to trace. Solid arrows show how evidence reaches the report. Dotted arrows lead to storage that a later run can read. Gemma labels describe the local-model configuration.

## 1. Financial statements and peer comparison

```mermaid
flowchart TD
    A["Subject CRN: select up to two accounts filings"] --> B["Companies House document metadata → accounts PDF"]
    P["Peer candidate: verify registry identity and select a compatible period"] --> B
    B -.-> C1[("Accounts cache: downloaded PDF")]
    B --> D["Locate statements from contents or headings"]
    D --> E["Read the PDF text layer where usable; otherwise render pages and run RapidOCR"]
    E --> F["Verify company and period; withhold figures if verification fails"]
    E -.-> C2[("Statement pages, discovery results and text boxes")]
    F --> G["Read known rows and dated columns in code"]
    F --> H["Temporary OKF: page Markdown, manifest and ambiguous candidate rows"]
    H --> I["Gemma proposes row-to-metric mappings"]
    F --> J["Structured table candidates: Gemma selects row and column IDs"]
    I -.-> C3[("Validated mapping and table plans")]
    J -.-> C3
    G --> K["Validate against the original cell: value, period, units, scope and conflicts"]
    I --> K
    J --> K
    K --> L["Subject: financial health and year-on-year movement"]
    K --> M["Peer: validate admission and calculate comparable ratios"]
    M --> N["Publish comparison, or a validated standalone ratio with the withholding reason"]
    K --> O["Uncertain or missing field: target the relevant statement or note"]
    O --> Q["Higher-resolution OCR of uncertain pages; validate again"]
    Q -.-> C4[("Refined page JSON")]
    Q --> K
```

For a trading peer, the fast OCR scan reads the title band first and checks each hit on the full page. If it cannot establish the necessary statement coverage, it falls back to broader heading discovery. Both routes use the same source validation. The temporary bundle supplies candidate context to the hybrid row mapper. The separate table interpreter works directly with structured rows, columns and evidence IDs. [Accounts reader](../agent/agent_ui/accounts.py) · [Discovery](../agent/agent_ui/document_discovery.py) · [Hybrid mapper](../agent/agent_ui/hybrid_accounts.py) · [Table interpreter](../agent/agent_ui/table_interpretation.py) · [Peer comparison](../agent/agent_ui/peer_comparison.py)

## 2. Detailed notes and filing-based peer discovery

```mermaid
flowchart TD
    A["Verified accounts PDF and previously read pages"] --> B["Detailed notes: scan headings with OCR where pages are missing"]
    B --> C["Build a section index with PDF page ranges"]
    C -.-> D[("Heading OCR and navigation index")]
    C --> E["Temporary OKF: write the document navigation index"]
    E --> F["Gemma selects indexed sections using Pydantic fields and sector runbooks"]
    F -.-> G[("Validated section-selection plans")]
    F --> H["Read selected pages; run OCR on cache misses and refine uncertain text as needed"]
    H -.-> I[("Selected pages and higher-resolution OCR")]
    H --> J["Code validates trading disclosures or banking notes, amounts, scope and excerpts"]

    A --> K["Peer leads and business overlap: read filing text and existing OCR"]
    K --> L["Screen candidate filing: retrieve bounded additional pages where needed"]
    L --> M["Temporary OKF: record cited activity and merchandise passages"]
    M --> N["Use filing evidence to screen overlap and resolve candidate identity"]
    N --> O["Selected peer enters the statement workflow above"]

    C --> P["Missing peer revenue: Gemma proposes note sections from the index"]
    P --> R["Reserve a matching scope-specific policy page when available"]
    R --> H
```

A page choice is a retrieval instruction. The note extractor still has to find the disclosure on that page. For example, an explicit company income-statement exemption can explain a missing turnover figure. It cannot establish a turnover amount. The targeted revenue retry uses the index and planning code directly; the general detailed-note workflow also creates a temporary navigation bundle. [Page selection](../agent/agent_ui/page_selection.py) · [Navigation and page OCR](../agent/agent_ui/document_navigation.py) · [Coverage retries](../agent/agent_ui/metric_coverage.py) · [Filing-based peer screening](../agent/agent_ui/filing_peers.py)

## 3. Issuer PDFs, web research and the report

```mermaid
flowchart TD
    A["Bank Pillar 3: issuer links, search or bounded browser discovery"] --> B["Optional browser fallback: Gemma chooses from observed links"]
    A --> C["Verify issuer website and fetch disclosure PDF"]
    B --> C
    C --> D["Read the PDF text layer directly; code checks regulatory scope, date and calculation basis"]
    D --> E["Bank or group ratios, or an explicit evidence gap"]

    W["Company web search and review-profile discovery"] --> T["Tavily search or extract, when used"]
    T -.-> S[("Expiring research-response cache")]
    T --> R["Verify review profile and published aggregate; Gemma can classify review snippets"]
    W --> V["Web findings and source-backed peer leads"]
    E --> Z["Report assembly: Gemma selects evidence highlights; code renders figures and citations"]
    R --> Z
    V --> Z
    F["Validated accounts, notes and peer evidence"] --> Z
    Z --> Y["UI report and PDF export"]
```

Pillar 3 uses a separate PDF text reader. A scanned disclosure without usable text can therefore leave a gap here even when the annual-accounts OCR path handles the same type of scan. Gemma can help navigate an issuer website; regulatory table extraction is performed in code. Web research, review sentiment and final report assembly do not create temporary document OKF bundles. [Pillar 3 reader](../agent/agent_ui/pillar3.py) · [Browser navigation](../agent/agent_ui/browser_research.py) · [Review verification](../agent/agent_ui/review_ratings.py) · [Sentiment](../agent/agent_ui/review_sentiment.py) · [Report assembly](../agent/agent_ui/local_report.py)

## What the next run can reuse

| Material | Lifetime and repeat-run behaviour |
| --- | --- |
| Companies House accounts PDFs | Stored under `.data/accounts` by a hash of the document metadata URL. Subsequent extraction identifies the PDF contents by SHA-256. |
| Statement and note reads | Versioned JSON tied to the PDF stores discovered statement pages, OCR or native text boxes, heading scans, selected note pages, and refined OCR. A warm run can skip the corresponding download, scan or page read. |
| Gemma extraction and selection plans | Matching inputs can reuse row mappings, table plans and note-selection plans. The table interpreter revalidates the plan against source cells. Its disk-plan cache can be disabled and is bypassed when temporary document memory is active. |
| Temporary OKF and document memory | Document bundles are created for a processing step and their Markdown is deleted on exit. Optional document memory lasts for the filing. The maintained sector runbooks remain in the repository and are loaded as guidance. |
| Search and review research | Successful eligible Tavily responses can be reused from `.data/research-cache.sqlite3` or `SEARCH_CACHE_PATH`. Search defaults to one hour; extracts are capped at 15 minutes. Google-grounded responses, browser pages and issuer Pillar 3 PDFs do not enter this reusable Tavily cache. |
| Diagnostics and published outputs | Audits and raw model-attempt files can remain on disk for inspection. The UI report, its PDF export, and the separate red-team campaign JSON are outputs. Their existence does not satisfy a future filing's extraction or validation checks. |

[Temporary bundle lifecycle](../agent/agent_ui/document_bundle.py) · [Document memory](../agent/agent_ui/document_memory.py) · [Maintained OKF runbooks](../agent/agent_ui/knowledge) · [Research cache and expiry](../agent/agent_ui/research_requests.py) · [Red-team JSON input and results](../redteam/run.py)
