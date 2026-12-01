# AI CA Office

**Aapke CA office ke liye AI staff.** Ye aapke Windows laptop par chalta hai. Parties WhatsApp par bill bhejti hain,
AI unhe padhta hai, GST/TDS check karta hai, Tally ka voucher **draft** banata hai, ek alag AI (Checker) use
dobara check karta hai, aur **aapke Approve karne ke baad hi** voucher Tally mein jaata hai.

> Simple rule: **AI sirf taiyaar karta hai, aap approve karte hain.** Aapki marzi ke bina Tally mein kuch nahi jaata.

---

## Vishay suchi

0. [Ye app kya hai](#0-ye-app-kya-hai)
1. [Install (Windows)](#1-install-windows)
2. [Tally Prime setup](#2-tally-prime-setup)
3. [Start karna](#3-start-karna)
4. [PC par app install](#4-pc-par-app-install)
5. [Phone par app](#5-phone-par-app)
6. [Cloudflare tunnel (HTTPS URL)](#6-cloudflare-tunnel-https-url)
7. [WhatsApp Cloud API setup](#7-whatsapp-cloud-api-setup)
8. [Free AI keys](#8-free-ai-keys)
9. [Roz ka kaam: WhatsApp commands](#9-roz-ka-kaam-whatsapp-commands)
10. [Windows ke saath auto start](#10-windows-ke-saath-auto-start)
11. [Backup](#11-backup)
12. [Har saal 1 April](#12-har-saal-1-april)
13. [Problem aaye to (FAQ)](#13-problem-aaye-to-faq)
14. [Roadmap: kya ho gaya, kya baaki hai](#14-roadmap-kya-ho-gaya-kya-baaki-hai)

---

## 0. Ye app kya hai

### AI staff (agents)

| # | Agent | Kaam |
|---|---|---|
| 1 | **Office Manager** | Aapki baat samajhta hai (WhatsApp, app, voice), sahi agent ko kaam deta hai, client clear na ho to poochhta hai |
| 2 | **Invoice Reader** | PDF / photo / Excel bill se party, GSTIN, invoice no., date, items, tax padhta hai |
| 3 | **Tally Accountant** | Purchase/Sales/Payment/Receipt/Journal voucher ka draft banata hai, sahi ledger chunta hai |
| 4 | **Bank Statement** | Bank statement (CSV/Excel/PDF) se Payment/Receipt/Contra entries banata hai |
| 5 | **GST Agent** | ITC eligible hai ya 17(5) blocked, RCM, GSTR-2B reconciliation (Excel report) |
| 6 | **TDS Agent** | Kaunsa section (194C/194J/194I/194Q...), rate, threshold, 40A(3) cash limit, 26AS match |
| 7 | **Compliance Calendar** | GSTR-1, GSTR-3B, TDS return, advance tax, ITR ki due dates + reminder |
| 8 | **Party Follow-up** | Parties se bills/documents mangwana, pending list, approved template se reminder |
| 9 | **Staff Task** | Staff ko kaam dena, deadline, shaam ki report |
| 10 | **Voice** | Voice note ko text mein badalna ("12,000 ya 1,20,000?" jaisa confirm bhi poochhta hai) |
| 11 | **MIS Reports** | Cash/bank balance, debtors/creditors, ledger, monthly sales/purchase Excel |
| 12 | **Checker** | Maker se **alag** AI + code rules: Dr = Cr, ledger exist, GST rate, IGST vs CGST+SGST, date, duplicate, TDS |

### Kaam kaise chalta hai (flow)

```
 Party / aap WhatsApp par bill bhejte hain (PDF / photo / Excel)
                     |
                     v
          [ Office Manager ]  -- kis client ka hai? (clear nahi to poochhega)
                     |
                     v
          [ Invoice Reader ]  -- party, GSTIN, invoice no., items, tax
                     |
                     v
        [ GST Agent ] + [ TDS Agent ]  -- ITC eligible? RCM? TDS section?
                     |
                     v
          [ Tally Accountant ]  -- voucher DRAFT (Tally mein abhi kuch nahi gaya)
                     |
                     v
              [ Checker ]  -- fail -> wapas maker ko (max 2 baar) -> phir bhi fail = aapko bata dega
                     |
                     v
   AAPKA APPROVE  (phone/PC app ka button  YA  WhatsApp "Approve" button / "approve 12")
                     |
                     v
                 [ Tally Prime ]  -- voucher post, GUID save (galti ho to /undo)
```

### Safety rules (code mein pakke, AI inhe tod nahi sakta)

1. **Bina aapke Approve ke Tally mein koi create/alter/delete nahi.** Draft 24 ghante baad expire.
2. **Sirf aap (owner numbers) command/approve kar sakte hain.** Parties sirf documents/message bhej sakti hain.
3. **Maker alag, Checker alag.** Checker fail = approve button nahi milega.
4. **Badi amount** (default ₹1,00,000 se upar) par double confirm: `YES 12`.
5. **Har kaam ka audit log** (`/log`).
6. **Undo:** posted voucher hata sakte hain, confirm ke baad.
7. **Masking:** PAN / Aadhaar / bank a/c number cloud AI ko jaane se pehle chhupa diye jaate hain. Poora data sirf
   laptop wale Ollama ko.
8. **Company lock:** Tally mein galat company khuli hai to posting block.
9. **Total / tax / reco difference** hamesha Python code se calculate, AI se nahi.
10. **Din ki pehli posting se pehle backup reminder.**

---

## 1. Install (Windows)

1. **Python install karein:** <https://www.python.org/downloads/> se **Python 3.11 ya naya** download karein.
   Installer ki pehli screen par **"Add python.exe to PATH"** zaroor tick karein, phir *Install Now*.
2. Ye `ai_ca_office` folder laptop par kahin rakhein (jaise `D:\ai_ca_office`). Path mein Hindi/special characters na hon to behtar.
3. Folder mein **`install.bat` par double-click** karein.
   - Ye `.venv` banata hai, libraries install karta hai (internet chahiye, 2-5 minute).
   - `config.yaml` banata hai aur **Notepad mein khol deta hai.**
4. `config.yaml` mein kam se kam ye badlein, phir **Save** karein:
   - `app_pin: "1234"` → apna PIN (app login ke liye)
   - `secret_key` → koi bhi lamba random text
   - `whatsapp.owner_numbers` → aapka number, country code ke saath, bina `+` (jaise `"919812345678"`)
   - Tally abhi nahi hai to `tally.enabled: false` (demo)

> Windows "Windows protected your PC" dikhaye to **More info → Run anyway**.

---

## 2. Tally Prime setup

Tally Prime ko app se baat karne dena hai (port 9000):

1. Tally Prime kholein → **F1 (Help) → Settings → Connectivity**.
2. **Client/Server configuration** kholein:
   - *TallyPrime acts as* → **Both**
   - *Enable ODBC* → **Yes**
   - *Port* → **9000**
3. Save karke **Tally Prime restart** karein.
4. Check: browser mein <http://localhost:9000> kholein → "TallyPrime Server is Running" jaisa message aana chahiye.
5. Jis client ka kaam karna hai, **uski company Tally mein khuli rakhein.** App mein client ki `tally_company` ka naam
   Tally ki company ke naam se exactly match hona chahiye (company lock rule).

> Tally laptop par hi chal raha hai to `config.yaml` mein `tally.url: http://localhost:9000` hi rehne dein.

---

## 3. Start karna

| Kaam | Kya karein |
|---|---|
| Normal (Tally ke saath) | **`start.bat`** par double-click |
| Demo (Tally ke bina, fake ledgers) | **`scripts\start-demo.bat`** par double-click |

- Ek kaali window khulegi — **use band na karein**, wahi server hai. Minimize kar sakte hain.
- 5 second mein browser mein <http://localhost:8000> khul jayega. PIN daal kar login karein.
- Band karna: kaali window band karein (ya Ctrl+C).
- Port badalna ho: `start.bat --port 8080` (ya `config.yaml` → `app.port`).

Command line se: `python main.py` (normal), `python main.py --demo` (Tally ke bina), `python main.py --port 8080`.

---

## 4. PC par app install

App ek **PWA** hai — browser se hi "install" ho jata hai, Start menu / taskbar par icon aa jata hai.

1. `start.bat` chalu rakhein.
2. **Chrome ya Edge** mein <http://localhost:8000> kholein.
3. Address bar ke right side **install icon** (monitor + down arrow) par click karein
   — ya **⋮ menu → "Install AI CA Office"** (Edge: **⋯ → Apps → Install this site as an app**).
4. Ab Start menu mein "AI CA Office" icon se seedha khulega. (Server, yaani `start.bat`, phir bhi chalu hona chahiye.)

---

## 5. Phone par app

### Ghar/office ke same WiFi par (sirf dekhna/kaam karna)

1. Laptop par `cmd` kholein → `ipconfig` → **IPv4 Address** dekhein (jaise `192.168.1.5`).
   (Server start hote waqt bhi LAN URL print hota hai.)
2. Phone (same WiFi) ke browser mein: `http://192.168.1.5:8000`
3. Windows Firewall poochhe to **Private networks → Allow** karein.

> **Dhyan dein:** phone par app **install** (aur offline cache / service worker) ke liye **HTTPS** chahiye.
> `http://192.168...` par page khulega par "Install app" shayad na aaye. Iske liye **Cloudflare tunnel ka
> `https://....trycloudflare.com` URL** use karein (agla step).

### Phone par install

- **Android (Chrome):** HTTPS URL kholein → **⋮ → "Install app"** ya **"Add to Home screen"**.
- **iPhone (Safari):** HTTPS URL kholein → **Share (□↑) → "Add to Home Screen"**.

---

## 6. Cloudflare tunnel (HTTPS URL)

Tunnel aapke laptop ke app ko ek **HTTPS internet URL** deta hai — phone app install aur **WhatsApp webhook**
dono ke liye zaroori. Free hai, router mein port kholne ki zaroorat nahi.

1. Pehle `start.bat` chalu karein.
2. **`scripts\tunnel.bat`** par double-click.
   - `cloudflared` nahi hai to khud install karega (winget se, warna seedha download `tools\cloudflared.exe`).
   - Ye chalata hai: `cloudflared tunnel --url http://localhost:8000`
3. Window mein ek line aayegi: **`https://kuch-random-words.trycloudflare.com`** → ise copy karein.
   - Phone app: yahi URL kholein.
   - WhatsApp webhook: `https://kuch-random-words.trycloudflare.com/webhook/whatsapp`
4. Tunnel window bhi **band na karein**.

> **Quick tunnel ka URL har restart par badal jata hai.** Har baar WhatsApp webhook URL update karna padega.

### Pakka (permanent) free URL — named tunnel

Iske liye Cloudflare account + ek apna domain (Cloudflare par) chahiye:

1. <https://dash.cloudflare.com> par free account banayein, apna domain add karein.
2. **Zero Trust → Networks → Tunnels → Create a tunnel → Cloudflared** → naam do (jaise `ca-office`).
3. Jo install command dikhe (`cloudflared service install <token>`) use **Admin cmd** mein chalayein — ye Windows
   service ban jati hai, restart par bhi chalti hai.
4. **Public Hostname** add karein: `office.aapkadomain.com` → Service `HTTP` → `localhost:8000`.
5. Ab hamesha `https://office.aapkadomain.com` — WhatsApp webhook mein ek baar daal dein, bas.

> Tunnel URL internet par khula hai — isliye app PIN mazboot rakhein (4 digit ka `1234` nahi).

---

## 7. WhatsApp Cloud API setup

Isse parties aur aap WhatsApp par bill bhej sakte hain, aur aap WhatsApp se hi approve kar sakte hain.

1. <https://developers.facebook.com> par login → **My Apps → Create App** → type **Business** chunein.
2. App mein **WhatsApp** product add karein (**Add product → WhatsApp → Set up**). Business portfolio chunein/banayein.
3. **WhatsApp → API Setup:**
   - Shuruaat mein Meta ka **test number** milta hai (sirf 5 verified numbers ko message). Apna number "To" list mein add karein.
   - Asli kaam ke liye **apna business number** add karein (wo number WhatsApp app par chalu nahi hona chahiye) aur verify karein.
   - **Phone number ID** copy karein → `config.yaml` → `whatsapp.phone_number_id`.
4. **Permanent access token** (test wala token 24 ghante mein expire hota hai):
   - <https://business.facebook.com> → **Business Settings → Users → System users → Add** (role Admin).
   - **Add assets** → apna app → full control.
   - **Generate new token** → app chunein → permissions `whatsapp_business_messaging`, `whatsapp_business_management`
     → expiry **Never** → token copy → `whatsapp.access_token`.
5. **App secret:** developers.facebook.com → App → **App settings → Basic → App secret** → `whatsapp.app_secret`
   (isse sirf Meta ke asli messages accept honge).
6. **Webhook:** WhatsApp → **Configuration → Webhook → Edit**:
   - Callback URL: `https://<aapka-tunnel>/webhook/whatsapp`
   - Verify token: wahi jo `config.yaml` mein `whatsapp.verify_token` hai
   - **Verify and save** (us waqt `start.bat` aur `tunnel.bat` dono chalu hone chahiye).
   - **Webhook fields → `messages` → Subscribe**.
7. `config.yaml`:
   ```yaml
   whatsapp:
     enabled: true
     phone_number_id: "1234567890"
     access_token: "EAAG...."
     verify_token: "my-verify-token"
     app_secret: "abcd...."
     owner_numbers: ["919812345678"]   # aap + partner, bina +
   ```
   Save karke `start.bat` restart karein. Ab apne number se `/help` bhej kar check karein.

### Kharcha (charges)

- Jab **party/aap pehle message karte hain**, to 24 ghante ki window mein reply (**service / user-initiated**)
  aam taur par free ya bahut sasta hota hai.
- Jab **app khud party ko pehle message** karta hai (reminder) — ye **business-initiated template message** hai,
  isme Meta **per-message charge** leta hai aur template Meta se approve hona chahiye.
- **Rates badalte rehte hain** — <https://developers.facebook.com/docs/whatsapp/pricing> par current India rates check karein.
- App kabhi bhi party ko bina aapke approval ke reminder nahi bhejta.

---

## 8. Free AI keys

App **bina kisi key ke bhi chalta hai** (rule-based fallback), par AI se padhai/samajh bahut behtar hoti hai.
Keys `config.yaml` → `ai.keys` mein daalein. Jo key khali hai wo provider skip ho jata hai.

| Provider | Key kahan se | config mein |
|---|---|---|
| Groq (fast) | <https://console.groq.com> → API Keys → Create | `ai.keys.groq` |
| Google Gemini (bill photo padhne mein achha) | <https://aistudio.google.com> → Get API key | `ai.keys.gemini` |
| OpenRouter (`:free` models) | <https://openrouter.ai> → Keys | `ai.keys.openrouter` |
| Hugging Face | <https://huggingface.co/settings/tokens> → New token (Read) | `ai.keys.huggingface` |

### Ollama (laptop par local AI — data bahar nahi jaata)

1. <https://ollama.com/download> se Windows installer chalayein.
2. `cmd` mein:
   ```
   ollama pull qwen2.5:7b
   ollama pull llava
   ```
3. Bas — app `http://localhost:11434` par khud dhoondh lega. (8 GB+ RAM chahiye; dheema ho sakta hai.)

### Confidentiality (zaroor padhein)

- **Free tier wale cloud AI aapka data apne model training mein use kar sakte hain.** Har provider ki terms padhein.
- Isliye **masking default ON hai** (`ai.mask_for_cloud: true`): PAN, Aadhaar, bank a/c, phone number cloud ko
  jaane se pehle `XXXX1234` ban jaate hain. **Ise band na karein.**
- Sabse sensitive kaam sirf **Ollama (local)** par hote hain.
- Models ke naam badalte rehte hain — sirf `config.yaml` → `ai.chains` mein naam badlein, code nahi.

---

## 9. Roz ka kaam: WhatsApp commands

App mein bhi same chat box hai — wahan bhi yahi commands chalte hain. Hindi/Hinglish/English normal bhasha bhi chalti hai.

| Command | Matlab |
|---|---|
| `/client Sharma Traders` | Ab se is client par kaam (active client) |
| `/ledgers` | Active client ke Tally ledgers + closing |
| `/pending` | Approval ke liye pending drafts |
| `approve 12` | Draft #12 Tally mein post karo |
| `YES 12` | Badi amount wale draft #12 ka double confirm |
| `reject 12` | Draft #12 cancel |
| `/undo 12` | Posted voucher #12 Tally se hatao (confirm poochhega) |
| `/reco Sharma 2026-10` | GSTR-2B vs books reconciliation (2B file saath bhejein) |
| `/docs Sharma` | Client ke aaye documents / kis party ka bill pending |
| `/due` | Agle 7 din ki due dates |
| `/tasks` | Staff ke open tasks |
| `/ai` | Kaunse AI chal rahe hain / keys set hain |
| `/log` | Aaj ka audit log |
| `/help` | Saari commands |

### Example A — Party ka bill

> Party Sharma Traders ke number se PDF bill aata hai.

App aapko WhatsApp par bhejta hai:
```
Draft #12 — ABC Pvt Ltd | Purchase
Sharma Traders  Inv ST/245  12-11-2026
Dr Purchase @18%        50,000.00
Dr Input CGST @9%        4,500.00
Dr Input SGST @9%        4,500.00
   Cr Sharma Traders    59,000.00
Checker ✅   ITC eligible  | TDS: 194Q nahi (limit se kam)
[✅ Approve] [❌ Reject] [✏️ Edit]
```
Aap **✅ Approve** dabate hain → Tally mein voucher post → "Posted ✅ Vch no 245".

### Example B — Voice command (blueprint wala)

> Aap WhatsApp par voice note bolte hain: *"Aaj HDFC se office rent 12,000 ki payment."*

Voice Agent text banata hai (amount saaf na ho to poochta hai: "12,000 ya 1,20,000?") → Office Manager Tally Accountant ko deta hai →
TDS Agent check karta hai: rent par 194-I threshold (₹50,000/month) cross hua ya nahi — hua to TDS line jodne ka sujhav →
Checker ✅ → aapko `Payment draft #13: Dr Rent 12,000 / Cr HDFC Bank` + buttons → Approve → Tally.
Amount ₹1,00,000 se upar ho to `YES 13` bhi bhejna padega.

### Example C — Mahine ki reco aur due dates

> Aap: `/reco Sharma 2026-10` + GSTR-2B Excel/JSON

App: `₹12,400 ITC 2B mein nahi — 5 parties. Excel bheja: reco_2026-10.xlsx` (sheets: Matched, Books-not-2B,
2B-not-Books, Amount-diff). Subah 9 baje app khud bhejta hai: aaj/is hafte ki due dates + pending drafts + backup reminder.
Shaam 7 baje staff tasks ki report.

---

## 10. Windows ke saath auto start

**`scripts\startup.bat`** ek baar double-click karein.

- Ye Startup folder (`shell:startup`) mein "AI CA Office" shortcut banata hai jo `pythonw main.py` chalata hai
  (bina kaali window ke, background mein).
- Laptop on → login → app apne aap chalu → <http://localhost:8000>.
- Hatana: **Win+R → `shell:startup` → "AI CA Office" delete**.
- Background wala server band karna ho: Task Manager → `pythonw.exe` → End task.
- Tunnel bhi auto chahiye to permanent named tunnel (section 6) use karein — wo Windows service ban jata hai.

---

## 11. Backup

Sabse zaroori data:
- `data\office.db` — saare clients, drafts, approvals, audit log
- `data\clients\` — aaye hue bills/documents aur reports
- `config.yaml` — aapki keys/settings

**`scripts\backup.bat`** double-click → `backups\ai_ca_office_2026-12-01_1830.zip` ban jata hai.

- Is zip ko **pen drive / Google Drive / doosre disk** par bhi copy karein (laptop kharab = sab gaya).
- Roz din ki pehli posting se pehle app reminder deta hai. Tally ka apna backup bhi alag se lete rahein.
- Restore: app band karein → zip extract karke `data\` aur `config.yaml` wapas `ai_ca_office\` mein rakhein.

---

## 12. Har saal 1 April

Budget ke baad TDS rates/limits badalte hain:

1. `skills\tds_rates_2026-27.md` copy karke naye saal ka naam dein (jaise `tds_rates_2027-28.md`) aur table mein
   section / rate / threshold update karein (Finance Act + CBDT notification se milayein).
2. Har client ka naya FY set karein (app → Clients) aur **Due dates → Generate** (naye FY ke liye).
3. `config.yaml` ke AI model naam bhi ek baar check kar lein (free models band/badalte rehte hain → `/ai`).

> AI ke tax jawab hamesha **"verify karein"** ke saath aate hain — final decision aapka.

---

## 13. Problem aaye to (FAQ)

| Problem | Hal |
|---|---|
| `install.bat`: "Python nahi mila" | Python dobara install karein, **"Add to PATH"** tick karke. Phir naya cmd/naya double-click. |
| pip install fail | Internet check; office proxy/antivirus ho to thodi der band karke try. |
| Browser: "This site can't be reached" | `start.bat` wali kaali window chalu hai? Usme error padhein. |
| Port 8000 busy | `start.bat --port 8080` aur browser mein `:8080`. |
| "Tally connect nahi" | Tally Prime khula hai? F1 → Settings → Connectivity → Both, port 9000. <http://localhost:9000> check. Ya demo mode. |
| "Company match nahi" / posting block | Tally mein sahi company kholein ya client ki `tally_company` spelling Tally jaisi karein. |
| Ledger "match nahi hua" poochhta hai | Sahi ledger naam bata dein — app yaad rakhta hai (ledger map). Suspense mein kabhi nahi daalta. |
| Draft ka Approve button nahi | Checker fail hua hai — issues padhein, Edit karke theek karein. Ya draft 24 ghante mein expire ho gaya. |
| Phone par page nahi khulta (WiFi) | Same WiFi? Laptop IP sahi? Windows Firewall mein Python ko Private network allow. |
| Phone par "Install app" nahi aata | HTTPS chahiye → tunnel URL use karein. |
| WhatsApp webhook verify fail | `start.bat` + `tunnel.bat` dono chalu? URL ke end mein `/webhook/whatsapp`? Verify token exactly same? |
| WhatsApp message aata hai, reply nahi | `whatsapp.enabled: true`? Access token expire (test token 24h) → permanent System User token. Number `owner_numbers` mein bina `+`? |
| Tunnel restart ke baad WhatsApp band | Quick tunnel URL badal gaya — Meta mein naya URL daalein, ya permanent named tunnel banayein. |
| AI jawab nahi deta | `/ai` bhejein — kaunsi key set hai. Key galat/limit khatam ho to agla provider try hota hai; koi na ho to rule-based. |
| Ollama nahi mila | Ollama app chalu hai? `ollama list` mein `qwen2.5:7b` hai? |
| Galat voucher post ho gaya | `/undo 12` → confirm. Audit log mein sab record rehta hai. |

Logs: `logs\` folder. Problem batate waqt kaali window ka error ka screenshot bhejein (keys/token hata kar).

---

## 14. Roadmap: kya ho gaya, kya baaki hai

| Phase (blueprint) | Kaam | Gate (aage badhne ki shart) | Code status |
|---|---|---|---|
| 1 — Foundation | WhatsApp/Telegram bot, AI router, Tally read (ledgers, balance), MIS Agent, Voice Agent, audit log | Balance aur ledger queries sahi aayein | ✅ Code ready |
| 2 — Entries with approval | Tally Accountant, Checker, Invoice Reader, Bank Statement, approve/undo buttons, client memory | 100 entries, zero galat post | ✅ Code ready |
| 3 — Tax & reco | GST Agent (2B reco), TDS Agent, Compliance Calendar | Ek pura mahina reco manual se match | ✅ Code ready |
| 4 — Office automation | Party Follow-up (WhatsApp), Staff Task Agent, daily summary | Party reminders sirf approved templates se | ✅ Code ready |

> Saara code ek saath ready hai, lekin blueprint ki salah maanein: **real clients par phase-by-phase chalu karein** —
> pehle 2 hafte sirf Phase 1 (reports) use karein, gate pass ho tab entries approve karna shuru karein.

---|---|---|
| 1 | Office Manager + Invoice Reader + Tally Accountant + Checker + Approve → Tally post, undo, audit log, demo mode | ✅ Is version mein |
| 2 | WhatsApp main channel (bills, commands, approve buttons), PWA app (PC + phone), Cloudflare tunnel, Telegram optional | ✅ Is version mein |
| 3 | GST Agent (ITC 17(5), RCM, 2B reco Excel), TDS Agent (rates, thresholds, 40A(3), 26AS match), Bank Statement entries | ✅ Is version mein |
| 4 | Compliance Calendar, Party Follow-up, Staff Tasks, Voice notes, MIS reports, subah/shaam summary | ✅ Is version mein |
| 5 | GST portal / TRACES / Income-tax portal se direct data download, return filing ka draft | ⏳ Aage — portals par login automation risky hai, abhi manual |
| 6 | Multi-user staff login (har staff ka alag PIN/role), multi-laptop sync, cloud backup automatic | ⏳ Aage |
| 7 | Fine-tuned local model (aapke purane approved vouchers se seekhna), aur zyada document types (e-way bill, credit note) | ⏳ Aage |

---

### Linux / Mac / Docker (optional)

- Linux/Mac: `scripts/install.sh` phir `scripts/start.sh` (demo: `scripts/start.sh --demo`).
- VPS / mini PC: `cp config.example.yaml config.yaml` → `docker compose up -d --build`.
  Tally container ke andar nahi chalta — `config.yaml` mein `tally.url` ko Tally wale PC tak point karein
  (same Windows PC par Docker Desktop: `http://host.docker.internal:9000`). Tally ka port 9000 internet par kabhi open na karein.

### Folder

```
ai_ca_office/
  install.bat, start.bat      <- yahi double-click karna hai
  config.yaml                 <- aapki settings (install ke baad banta hai)
  scripts/                    <- start-demo, tunnel, startup, backup (+ .sh Linux/Mac)
  data/office.db, data/clients/   <- aapka data (BACKUP!)
  skills/                     <- TDS rates, accounting rules (har saal update)
  agents/ core/ channels/ web/    <- program (chhedne ki zaroorat nahi)
```
