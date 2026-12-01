# Purchase voucher rules (GST)
- Dr "Purchase @<rate>%" = taxable value (har rate ke liye alag ledger).
- Intra-state (party GSTIN ke pehle 2 digit == client state code): Dr "Input CGST @<rate/2>%" + Dr "Input SGST @<rate/2>%".
- Inter-state: Dr "Input IGST @<rate>%".
- Cr party ledger = invoice total. 1 rupee tak ka farak "Round Off".
- Reference = party invoice no, date = invoice date.
- Sec 17(5) blocked items (motor car, food, club, personal) -> ITC nahi; owner ko batao.
- Same party + same invoice no dobara aaye -> duplicate, entry mat banao.
