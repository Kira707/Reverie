---
name: document-paper-reading
description: "Read uploaded papers, reports, or contracts when the answer needs exact sections, methodology, tables, formulas, or clickable page and line evidence."
mode: pull
---

# Document and paper reading

## Locate the authoritative document
- Identify the file, version, and section the user is asking about.
- Use indexed search to locate relevant passages if retrieval is available.
- If search yields no usable result, locate the parsed companion and inspect its headings with workspace tools.
- If two versions share a title, verify filename and internal date before comparing conclusions.
- Treat a missing or pending companion as a parsing state. Check the original file and report what is accessible.

## Read in context
- Use the citation's parsed_path and exact start/end lines to reread the passage.
- Read adjacent lines for definitions, exceptions, footnotes, and cross-references.
- If a term is ambiguous, search its definition and follow references to the controlling section.
- Check section titles and page markers before deriving page numbers from line positions.
- Distinguish the original page number from the line number in the parsed Markdown.
- If the document carries its own printed page numbering, clarify which numbering a citation uses.
- If a legacy companion has no page markers, cite the known line span and leave the page unspecified.
- Preserve structured reference tokens as emitted by retrieval so the user can open the same passage.

## Handle evidence types
- For a table, check the headers, units, denominator, and notes before transcribing a cell.
- If a table crosses pages, verify repeated headers and continuation rows.
- If PDF reading order looks wrong, check the original layout when available and mark uncertain ordering.
- For formulas, verify symbol definitions, subscripts, and the domain where the expression applies.
- For figures, pair any quoted value with its legend and axis scale.
- For research methods, inspect selection, controls, and the endpoint before generalizing results.
- For a secondary citation inside the document, distinguish its claims from a source you have directly inspected.
- For requirements, capture modal verbs, conditions, exceptions, and the responsible party.

## Answer at the requested depth
- Summarize the document's claim and the evidence behind it in separate sentences where needed.
- Quote only the smallest passage necessary to support exact wording.
- If several versions disagree, cite each version at its own page and line span.
- If parsing omitted a visual or cannot establish a value, say exactly what remains unreadable.
- Report which result is stated, derived, or uncertain.
- For a derived value, provide inputs and enough calculation detail to repeat it.
- Use footnotes or a compact table for independent evidence items.
- Verify that each final reference points to the claim it supports.

Load `references/evidence-checks.md` before reporting a value from a table or a conclusion that depends on several pages.
