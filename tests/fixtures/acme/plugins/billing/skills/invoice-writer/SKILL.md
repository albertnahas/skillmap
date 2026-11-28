---
name: invoice-writer
description: >-
  Writes customer invoices from an order: line items, taxes, totals and the payment
  terms, ready to send as a PDF.
when_to_use: "Creating or correcting an invoice for a customer order."
allowed-tools: Read, Skill(core:formatter)
---

# Invoice writer

1. Read `references/rates.md` for the tax rates.
2. Format the totals with the `Skill(core:formatter)` tool.
3. For quotes, use `billing:quote-writer` instead.
4. Archive with `/core:archive-old` when done.
5. Look up the customer with `crm:lookup` first.
6. Check [the terms](references/terms.md) before sending.
7. Schedule the nightly run with the `core:nightly` workflow.
8. Link customers as `[Name](../customers/acme.md)` in notes.

```markdown
Example: [link](references/example-output.md)
```
