# Sales voucher rules (GST)
- Dr party (debtor) = invoice total.
- Cr "Sales @<rate>%" = taxable value per rate.
- Intra-state: Cr "Output CGST @<rate/2>%" + Cr "Output SGST @<rate/2>%". Inter-state: Cr "Output IGST @<rate>%".
- Place of supply = buyer ka state (GSTIN ke pehle 2 digit).
- Invoice no = voucher no; GSTR-1 ke liye HSN + rate sahi hona chahiye.
