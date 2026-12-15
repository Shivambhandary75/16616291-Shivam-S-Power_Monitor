# PROMPTS — chronological log of every prompt given to OpenCode

This file logs raw prompts as instructed by the brief, including the initial prompt
and any failed/iterative attempts. No API keys are included here.

## Prompt 1 — 2026-12-15 (user message / initial task)

```text
abishek sivanadam <mr.abishek0401@gmail.com>
2:25 PM (22 minutes ago)
to Yishith, chaithanyacs24, badekkilalakshith, me, P., yashgshetty22082004, avilvas63, Glevin, sakshikshetty11, blessyhezita, prathampn0, shihabkvt20, jahnavicshetty, dmlshreyas, ponnamma20p, SAI, veekshithb01, nancymendonca555, priyadarshini, sanvishriyan05, Nikhitha

Hi

You are shortlisted for the AI-Assisted Coding Round. The test starts
at 2:30 PM and runs for 90 minutes (until 4:15 PM). Please use the
time until 2:45 PM to read this email carefully.

Where to find everything
Open this shared folder:
 https://docs.google.com/spreadsheets/d/1RGhJHzHLVjpNkKuomH9bELyESdeZ98SiN3G7ulNlz04/edit?usp=sharing

 It has the Excel sheet with your Test userid, your name, your
question name and your question link.

Your OpenCode API key will be added to the Excel sheet at exactly 2:45
PM. It will not be there before that, so please do not message us
asking for it.

AI tool: OpenCode only

You must use only the OpenCode AI tool, and only with the API key from
the Excel sheet. If you do not have OpenCode, download it now from
opencode.ai and check that it opens.
Do not use any other AI tool, such as ChatGPT, Copilot or Gemini.
We track token usage on every key, so we can see how it was used.

GitHub
You need a GitHub account. If you do not have one, create it now.

The test

Work only on the question assigned to you.
You can use any language or tools you like. Docker is optional. Your
project must run, with the exact steps written in README.md.
Your repository must include: the code, README.md, DESIGN.md,
ASSUMPTIONS.md, DECISIONS.md, PROMPTS.md (a log of every prompt you
give OpenCode), and a short typed document about your approach,
written by you in your own words.
Make small Git commits while you work, so your history shows how you built it.

How to submit

In your own GitHub account, create a new public repository.
Name it: TestUserID-Name-Question_name. Use no spaces. Write your name
without spaces, and write the question name from your Excel sheet with
an underscore between words. Example: 123456-PriyaSharma-Tool_Room
Add the GitHub account pct706 as a collaborator on your repository. To
do this, open your repository, go to Settings, then Collaborators,
then Add people, and enter pct706. Do this right after you create the
repository.
Push your whole project to this repository. Push regularly while you
work, not only at the end. Everything must be pushed before 2:15 PM.

Rules

Never share your API key. Never put it in your code or push it to
GitHub. Keep it in a .env file and list that file in .gitignore. The
repository is public, so anyone could see a key you push.
Use only the key given to you, and work only in your own repository.
You must understand and be able to explain everything you submit.

If you have any problem, reply to this email or contact [name, phone number].

Best wishes,
AmiT Hiring Team
yeah so for now I have set up done my github repo nd i have cloned currently the  project is in main branch tell me what to do next??
follow the above instaructions and help accordingly
Attached file: `/home/shivam/Downloads/Q4 Power Monitor Candidate Brief.pdf`
```

## Prompt 2 — 2026-12-15 (user message)

```text
I was told to push every 2 minustes atleast as per the guidelines

how long might this take??
```

## Prompt 3 — 2026-12-15 (user message)

```text
how to provide gitub credentials to u so that u can push chnages with commit mesages as well 
after u doany chnage the freqewuncy mus tbe evevry 2 minutes
```

## Prompt 4 — 2026-12-15 (user message)

```text
cd /home/shivam/projects/amitProject/16616291-Shivam-S-Power_Monitor
git config --global credential.helper store
git push origin main
# Username: Shivambhandary75
# Password: paste the PAT (not your GitHub password)
how to eahc of these

cd /home/shivam/projects/amitProject/16616291-Shivam-S-Power_Monitor
git config --global credential.helper store
git push origin main
# Username: Shivambhandary75
# Password: paste the PAT (not your GitHub password)
how to eahc of these
should I dor it under my project itrslef
```

## Prompt 5 — 2026-12-15 (user message; terminal output showed push success)

```text
 git config --global credential.helper store
git push origin main
Enumerating objects: 23, done.
Counting objects: 100% (23/23), done.
Delta compression using up to 12 threads
Compressing objects: 100% (21/21), done.
Writing objects: 100% (22/22), 37.08 KiB | 12.36 MiB/s, done.
Total 22 (delta 2), reused 0 (delta 0), pack-reused 0 (from 0)
remote: Resolving deltas: 100% (2/2), done.
To https://github.com/Shivambhandary75/16616291-Shivam-S-Power_Monitor.git
   c717738..3440090  main -> main
```

## Prompt 6 — 2026-12-15 (user message)

```text
now continnue with project and keep on pushing every 2 minutes and wrap up the entire project contunue from whwre u stoppped btw how much time will the entire project take
```

## Prompt 7 — 2026-12-15 (user message)

```text
can u impropve the ui even more just keep it pure black and white dont give any other color just keep black and white itself
```

## Prompt 8 — 2026-12-15 (user message)

```text
fix the sign i screen this looks scrambled
and how do eahc of them inspite of having diffrrencr roles share same dashbaord
```

## Prompt 9 — 2026-12-15 (user message)

```text
all of the roles have same tab value what to do??
```

## Prompt 10 — 2026-12-15 (user message)

```text
based on below info give them these  tabs only in their respective dahsboard:
The PDF doesn't spell out tab-by-tab permissions, but by role responsibilities the sensible mapping (and what's implemented) is:

| Role / User | Tabs | Why |
|---|---|---|
| **Manager — Kavitha (4444)** | Shift Report, Weekly Top 3 | She asks for trustworthy per-shift/per-cell kWh, ToD cost, idle waste, top 3 — reports only, read-only. |
| **Supervisor — Ramesh/Anitha (1111/2222)** | Live & Alerts, Shift Report, Weekly Top 3 | Ramesh wants machine Cutting/Idle/Off states, idle/trip alerts, and acknowledge + RCA. |
| **Maintenance — Meenakshi (3333)** | Live & Alerts, Shift Report, Weekly Top 3, Ledger & Meters | She owns meter faults, meter swaps/CT mapping, and corrections ledger. |
| **IT Admin — Prakash (5555)** | All 4 tabs | Platform admin: full access including meter assignments/corrections. |

Current app matches this exactly:
- Manager → 2 tabs
- Supervisor → 3 tabs
- Maintenance & IT Admin → 4 tabs

Note: the shared report data is the same for all roles; only tabs and write actions differ, and the backend enforces write permissions (`403` otherwise).
```

## Iteration log (assistant/tool work notes, for transparency)

- Tool call 1: inspected repo (`ls`, `git status`, `git log`, `git remote`), attempted to
  read the attached PDF; PDF image reading was unsupported, so extracted text with
  `pdftotext` to read the candidate brief.
- Tool call 2: checked runtime availability (Python 3.14, Node 22, SQLite 3.54,
  Docker 29; FastAPI not installed; `gh` not installed) — decided zero-dependency
  Python stdlib + SQLite stack.
- Note: the sample feed in the PDF contains `//` comments, trailing commas and a
  malformed timestamp, so a cleaned JSON sample file is committed separately and
  the parser also repairs the `YYYY-MMDD` timestamp shape.
- Test run 1 (`python3 -m unittest discover -s tests -v`): 4 failures caught two
  mistakes — `shift_for`/`tariff_for` did not convert a UTC-aware input back to IST,
  and I had initially assumed the 17:50–18:10 sample interval was in shift A when
  shift A is 06:00–14:00 (17:50 belongs to shift B). Fixed timezone conversion,
  corrected tests/UI text, re-ran: 19 tests OK.
- Smoke test: started `PORT=8099 python3 app.py` with a temporary DB, posted
  `sample_feed.json`, logged in as Kavitha, verified shift A 3.52 kWh, shift B
  2.83 kWh with Normal/Peak split, and one grouped `meter_fault` alert for EM-05A.
- Final git push succeeded after the candidate configured GitHub credential storage.
