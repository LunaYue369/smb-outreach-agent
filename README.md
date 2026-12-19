# SMB Cold Outreach Agent

[Case study](https://lunayue369.github.io/projects/smb-outreach-agent.html) · [Portfolio](https://lunayue369.github.io)

**A multi-user cold outreach agent for sales teams that sell to small and mid-sized businesses, run from Slack.** It finds local businesses on Google Maps, finds a contact address for each one, researches the company, writes a personal email in the salesperson's own voice, sends it from their Gmail at configured intervals, and reads the replies. Built on Slack Bolt, the OpenAI API, the Gmail and Drive APIs and Firestore.

> Portfolio version of a system I built and ran in production. The application code is the real one. The company it sells for (Pinecrest Software), its products, the salespeople, their templates and every address are invented, and the tests were written for this version. See [Sample data](#sample-data).

## Why this exists

A salesperson who writes cold email by hand does four jobs for every message: find a business, identify a contact address, learn enough about the business to say something specific, and write. That is ten minutes for an email that will probably not be answered, so most people stop personalizing after the first dozen.

The usual shortcut is a mail-merge tool: one template, a thousand recipients, `{first_name}` at the top. It sends the same paragraph to a plumber and a dentist, and it sends to `noreply@` and to the web designer whose address was in the page footer.

Handing the whole thing to an LLM has its own failure. The model signs with a name it made up, quotes a statistic nobody measured, writes as if it were the recipient, and greets a plumbing company with "Dear [Name]".

This project gives the model the two jobs it is good at, reading a company's website and writing a short note about it, and keeps everything that must be right in code: who gets emailed, which address, which template, the greeting, the signature, how fast, and never the same address twice from the same sender.

## What it does

- **Finds prospects.** `prospect plumbers in Tacoma, WA --template comprehensive` runs a Google Maps scraper, parses the results and drops every company that was prospected before by anyone on the team, matched on website domain, phone number or name plus city.
- **Screens a contact address.** When the listing has no email, the agent crawls the company's contact pages and scores every candidate: a `mailto:` link beats structured data, which beats visible text, which beats raw HTML. Addresses on the company's own domain and prefixes like `info@` score higher. Placeholders, tracking hashes, `noreply@` and infrastructure domains are removed, and the winner's domain must have an MX record. This is a domain-level screening rule; it does not confirm that a mailbox exists.
- **Leaves a checkpoint for a person.** The result is a CSV in the salesperson's Drive folder. Nothing is sent until they run `auto`, so the list can be read and edited first.
- **Routes each list to a template.** The template name is part of the file name (`prospect_<time>__comprehensive.csv`). A file with no tag or an unknown tag is skipped with a message, never sent with a default.
- **Researches each company.** One model call per company reads the listing data and the first 3,000 characters of the website and returns a pain point, talking points and personalization hooks. Briefs are cached by domain for 30 days, and a brief that failed to parse is never cached.
- **Writes in the salesperson's voice.** Prompts are layered: shared product facts, the agent's role, and a file per salesperson per template. A template can pitch both products, one product, or nothing at all (a research question).
- **Reviews before sending.** A reviewer agent scores each draft and rejects it with reasons. The copywriter rewrites with that feedback, up to three rounds. A draft that never passes is recorded and not sent.
- **Supports fixed templates.** A static template fills in the first name and sends, with no model call and no cost.
- **Sends with explicit controls.** Each salesperson sends from their own Gmail. Sends are spaced at configured intervals, and `stop auto` takes effect before the next email.
- **Reads the replies.** Bounces, out-of-office notices, spam notices and auto-replies are classified by rules. Human replies are analyzed by a model for sentiment, intent, objections and follow-up advice and posted to Slack.
- **Learns from bounces.** A bounced address is blocked for everyone. Three bounces block the whole domain.
- **Reports.** `report` is computed by code: reply rate by industry, subject line, email length and time to reply. `insights` asks a model what to change. `usage` shows tokens and estimated cost per campaign, and admins see the whole team.

## How it works

```mermaid
flowchart TD
    A[Slack: prospect query] --> B[Google Maps scraper]
    B --> C[Dedup against team history - code]
    C --> D[Find and score contact address - code]
    D --> E[CSV in Drive, tagged with template]
    E --> F[Slack: auto]
    F --> G{Template type}
    G -- static --> S[Fill in name - code]
    G -- AI --> H[Research company - LLM, cached]
    H --> I[Write - LLM]
    I --> J[Add greeting and signature - code]
    J --> K[Review - LLM]
    K -- rejected, under 3 rounds --> I
    K -- rejected 3 times --> X[Recorded, not sent]
    K -- approved --> L[Send from Gmail at configured intervals]
    S --> L
    L --> M[Slack: track]
    M --> N[Classify reply - code]
    N -- human --> O[Analyze reply - LLM]
    N -- bounce --> P[Junk list]
    O --> Q[Slack notification, report, insights]
```

Each salesperson is a Slack user with their own Gmail token, Drive folder, templates, send history and usage ledger. A campaign and a reply tracker run as background threads per user, and one user's run never reads another user's data. The prospect history and the junk list are shared on purpose, so two people do not contact the same company.

| Job | Done by | How it is kept honest |
|---|---|---|
| Choose who gets an email | Code | Dedup on three keys across the team; a salesperson never emails the same address twice |
| Choose the address | Code | Scored extraction, junk filters, MX check, bounce feedback |
| Choose the template | Code | Read from the file name; unknown or missing means skip |
| Research | LLM | JSON with fixed keys; validated before it is cached |
| Subject and body | LLM | Must contain a `Subject:` line or the draft fails; a greeting, sign-off or P.S. the model adds is stripped |
| Greeting and signature | Code | Taken from the template config, never from the model |
| Approve or reject | LLM | An unparseable verdict counts as a rejection; three rejections discard the email |
| Pace and stop | Code | Configured send intervals; the stop flag is checked before every send |
| Classify replies | Code, then LLM | Rules decide bounce, out of office, spam notice and auto-reply; only human replies reach the model |
| Statistics | Code | Computed from stored emails and replies; the model sees the numbers, it does not produce them |

## Design decisions

- **The model never touches identity.** Sender name, signature, phone number and links come from configuration. The reviewer rejects a body that invents them, and code removes a sign-off before the real one is appended.
- **A file is the approval step.** Putting a CSV in Drive between prospecting and sending gave the sales team a place to look at the list, delete rows and add their own, without building an approval screen.
- **Routing is explicit.** An earlier version fell back to a default template when the file name had no tag. It was removed: a list sent with the wrong pitch cannot be unsent.
- **Skip the model when a rule will do.** Static templates, reply classification and all statistics cost nothing. Research is cached. The usage ledger shows the cost of each step so the expensive one is visible.
- **Additive prompts.** A per-template file only states what is different for that salesperson. Product facts live in one shared file, so a price changes in one place.
- **Fail one, not all.** A company whose draft fails is retried up to three times, then recorded as failed, and the rest of the campaign continues. A failed research call yields an empty brief for that company only.
- **Shared memory of mistakes.** Bounces feed a junk list used by every later prospecting run.

## Sample data

The agent is data-driven: the product facts, the agent roles and every salesperson's voice are markdown files, and users and templates are one JSON file. None of the code knows what is being sold. To show that, and because real product material, colleagues and client lists do not belong in a public repository, this version ships with an invented setup:

- **One fictional seller, "Pinecrest Software"**, with two products (invoicing and crew scheduling) described in `agents/souls/_shared.md`.
- **Three users** in `config/users.json`: an admin and two salespeople, Avery and Jordan.
- **Four templates**: `comprehensive` (both products, no prices), `discovery` (a research question with no pitch), `local` (a neighborly note about one product) and `quick-note` (static, no model call).
- **Five agent role files** and three per-template copywriter files.

Names, phone numbers and the `.example` and `.test` domains are placeholders. The Drive folder ids in `config/users.json` must be replaced before use.

## Repository layout

```
main.py        Slack entry point
core/          command router, per-user run state, user and template config
agents/        researcher, copywriter, reviewer, reply analyzer, reporter, prompt layering
agents/souls/  shared product facts and one role file per agent
auto/          pipelines: prospect, campaign run, reply tracking, reports
services/      email finder, junk list, Gmail sending, reply detection, Drive, Firestore, statistics, usage ledger
slack_ui/      Block Kit progress and result cards
config/        users.json and per-salesperson copywriter files
tests/         170 tests
```

About 4,300 lines of application code and 1,600 lines of tests.

## Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest
```

All 170 tests run offline in about ten seconds. Model calls are replaced by a scripted fake client, Firestore by an in-memory fake, and Gmail, Drive and the scraper by stubs. They cover address extraction and scoring, the junk list, prospect dedup, template routing, the write-review loop, a whole campaign run including the stop signal, reply classification and matching, statistics, the usage ledger, the research cache and the command router.

The production system had no automated tests; these were written for this version. The Google OAuth flow, the Drive client and the scraper subprocess are stubbed, not tested.

## Running it

Needs Python 3.10+, a Slack app in Socket Mode, an OpenAI key, a Google Cloud project with the Gmail and Drive APIs and Firestore enabled, an OAuth client file, and the [gosom/google-maps-scraper](https://github.com/gosom/google-maps-scraper) binary. Copy `.env.example` to `.env`, register your Slack user id and Drive folder in `config/users.json`, then:

```bash
python main.py
```

In a direct message with the bot:

```
auth                                             connect your Gmail and Drive
prospect plumbers in Tacoma, WA --template comprehensive
auto                                             send every tagged list in your Drive folder
stop auto                                        stop before the next email
track                                            watch for replies
report | insights | usage | templates | help
```

Emails, the research cache and the prospect history are stored in Firestore. Reply logs, the usage ledger and the junk list are JSON files under `data/`.

## Notes on language

The prompts, the Slack messages and the logs were already in English. For this public version the Chinese code comments were replaced by short English docstrings, and all product and persona files were rewritten for the fictional company. The rewritten prompts have not been tuned against a live model, so expect to adjust them before real use.

Cold email is regulated. A salesperson's run never emails the same address twice, and the agent surfaces unsubscribe requests and complaints in Slack, but it does not insert an opt-out notice or a postal address, and opt-out requests are not enforced by code. It is not a compliance-ready sending system. Verify the legal and provider requirements that apply to you before any live use.

## Tech stack

- **Agents**: five model roles orchestrated in Python, write-review loop with feedback and retry, layered prompts per user and template
- **LLM**: OpenAI API (JSON mode for structured outputs), domain-keyed research cache, per-campaign usage and cost ledger
- **Integrations**: Slack (Bolt, Socket Mode, Block Kit), Gmail API, Google Drive API, per-user OAuth completed inside Slack
- **Data**: Firestore, JSON files, pandas for spreadsheet input
- **Lead discovery**: Google Maps scraper, BeautifulSoup, dnspython for MX checks
- **Concurrency**: thread pools for research, writing and reply analysis; per-user background threads; a semaphore on the scraper
- **Testing**: pytest, 170 offline tests with scripted LLM and in-memory Firestore fakes
