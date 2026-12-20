# Snowline Box

An offline tutor for high school students who are snowed in with no internet.
A Windows laptop runs a small local model and serves a web page over its own Wi-Fi hotspot.
Students join that Wi-Fi on any phone and ask questions about one textbook chapter, or anything else.
Answers from the chapter say which paragraph they came from, and other questions get a short general answer, labelled as such.
It works wherever students gather with no internet, such as a school, a hostel or a community room.
Every question is kept on the laptop, and when the internet comes back it is pushed to AWS so the teacher can see what the students asked.
The teacher can also set today's chapter on the AWS page, and the box downloads it the next time it is online.

Built for Winter Hacks 2026 (WeMakeDevs x AWS).

## How it works

```mermaid
flowchart LR
    phones["Students' phones"] -- "hotspot Wi-Fi, no internet" --> box

    subgraph laptop["Laptop: works fully offline"]
        box["FastAPI + question queue"] --> agent["Strands Agents"] --> model["Ollama: llama3.2:3b"]
        box --> outbox[("SQLite outbox")]
    end

    agent -. "or on the school network" .-> campus["Campus GPU desktop: Ollama, bigger model"]

    outbox -- "every 60s, when online" --> api
    api -- "today's chapter, when it changes" --> box

    subgraph aws["AWS, deployed with SAM CLI"]
        api["API Gateway HTTP API"] --> fn["Lambda"]
        fn --> table[("DynamoDB: one item per question")]
        fn --> bucket[("S3: raw batches, today's chapter")]
    end

    teacher["Teacher's browser"] --> api
```

On the laptop (`app.py`):

- `content/chapter.txt` starts with a `# <chapter title>` line, then paragraphs separated by blank lines.
  The box won't start without the title line, because the phone page and the replies name the chapter.
  A teacher can replace it from the teacher page on AWS, see below.
- For each question, the 3 paragraphs that share the most words with it are picked (plain keyword overlap, no embeddings).
- A [Strands Agents](https://strandsagents.com) agent with the Ollama model provider answers from only those paragraphs, in 2 to 4 short sentences, pitched at a high school student, and the answer names the paragraphs it used.
- If no paragraph matches, or the chapter doesn't hold the answer, a second call gives a short general answer instead, labelled "General answer, not from the chapter."
  That call answers any subject and knows the chapter's title.
  Questions about the class itself, like "what can I ask?", also get the first sentence of each paragraph, so the reply can suggest chapter questions.
  Only those get it, because with the outline a small model steers every general question back to the chapter.
- Questions go into a queue with one worker, so the laptop runs one model call at a time and each phone sees "You're number N in line".
- Every answer is saved to a local SQLite outbox (`snowline.db`) with the student's nickname, the chapter title, the paragraphs used and the time.
- When `SNOWLINE_SYNC_URL` and `SNOWLINE_SYNC_SECRET` are set, a sync job pushes unsynced rows to AWS every 60 seconds, 50 at a time, and marks them synced only after AWS accepts them.
- After each successful sync it asks AWS for today's chapter, sending the ETag of the last one it downloaded, so an unchanged chapter is a 304 with no body.
  A new chapter is checked, written to `content/chapter.txt` atomically and swapped in without a restart.
  Questions already in line are still answered on the chapter they were asked about.
  A malformed download is logged once and the current chapter stays.
  Once a teacher has uploaded a chapter, it replaces any hand edit to `content/chapter.txt` the next time the box is online.
- `static/index.html` is the phone page: one file, no CDNs, no external fonts.
  It names the chapter and asks for a nickname once.
  Under "In this chapter" it lists every paragraph by its first sentence, and tapping one opens the rest.
  Each answer shows "From the chapter, paragraph N", which opens that paragraph, or "General answer, not from the chapter".
  It also shows the 10 most recent questions and an Online/Offline badge with "Last synced".
  It also shows which model is answering (`Tutor: <model>`), so everyone can see it.
- `GET /status` returns the model name and the chapter title, and the startup line prints the model, the Ollama address and the chapter.
  `GET /chapter` gives the phone page the chapter's title and paragraphs.

On AWS (`infra/`):

- One Python Lambda behind an HTTP API.
- `POST /sync` needs the sync secret in the `x-snowline-key` header.
  It writes the raw batch to S3 and each question to DynamoDB (partition key `device`, sort key `asked_at`), so a resent batch overwrites itself instead of duplicating.
  Each question keeps its chapter title, so the teacher sees which chapter it was about.
- `GET /` is the teacher page, and `GET /questions` (teacher key in the same header) returns the latest 100 questions and the most asked words.
  General answers are marked, so the teacher sees which questions went beyond the chapter.
- The teacher page has a "Today's chapter" box: paste the text or pick a `.txt` file, then press Save chapter.
  `PUT /chapter` (teacher key) checks the format (a `# <title>` line, at least one paragraph, at most 100 KB) and saves it to S3 as `chapter.txt`.
- `GET /chapter` (sync secret, or the teacher key for the page) returns it with an ETag, and answers 304 when the caller already has that version.

## Run the box (Windows PowerShell)

Needs Python 3.11+ and [Ollama](https://ollama.com/download).

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
ollama pull llama3.2:3b
.venv\Scripts\python app.py
```

On startup it prints the model, the Ollama address and the addresses to open on a phone, for example `http://192.168.137.1:8000`.
The first time, Windows Firewall asks about Python: allow it on **private networks only**.

### Phones on the laptop's Wi-Fi

1. Settings > Network & internet > Mobile hotspot, turn it on.
2. Phones join that hotspot.
3. Start the box, then open the address it prints on the phone (usually `http://192.168.137.1:8000`).

If Windows won't start the hotspot without internet, turn on a spare phone's hotspot with mobile data off, connect the laptop and the students' phones to it, and open the laptop's IPv4 address from `ipconfig`.

### Settings

| Environment variable | Default | What it does |
| --- | --- | --- |
| `SNOWLINE_MODEL` | `llama3.2:3b` | Ollama model to answer with |
| `SNOWLINE_OLLAMA_HOST` | `http://localhost:11434` | Where Ollama runs: this laptop, or a GPU desktop on the school network |
| `SNOWLINE_DB` | `snowline.db` next to `app.py` | The local outbox |
| `SNOWLINE_SYNC_URL` | not set (sync off) | `ApiUrl` from `sam deploy` |
| `SNOWLINE_SYNC_SECRET` | not set (sync off) | The `SyncSecret` you chose at deploy |

## Pick a model for the box

It is the same software on every box, and the model is one setting.

| Box | Model | Ollama tag | Download |
| --- | --- | --- | --- |
| Laptop, 8 GB RAM | Qwen2.5 1.5B | `qwen2.5:1.5b` | about 1 GB |
| Laptop, 16 GB RAM (our demo) | Llama 3.2 3B | `llama3.2:3b` | about 2 GB |
| Laptop, 16 GB RAM + 4 GB GPU (our demo) | Qwen3.5 9B | `qwen3.5:9b` | about 6.6 GB |
| Desktop with an 8 GB+ GPU | Llama 3.1 8B | `llama3.1:8b` | about 5 GB |
| Desktop with a 16 GB+ GPU | Qwen2.5 14B | `qwen2.5:14b` | about 9 GB |

We tested both laptop models on the same laptop (16 GB RAM, RTX 3050 with 4 GB).
Llama 3.2 3B answers in about 2 seconds.
Qwen3.5 9B gives fuller answers in about 12 seconds, because most of it runs on the CPU.
The two desktop rows are not tested yet.

Thinking is turned off for every model, so reasoning models such as Qwen3.5 answer straight away instead of using up their answer length on thinking.

To switch the model, stop the old one first, so the two don't share the GPU:

```powershell
ollama stop llama3.2:3b
```

```powershell
$env:SNOWLINE_MODEL = "qwen3.5:9b"
```

```powershell
.venv\Scripts\python app.py
```

On a laptop with 8 GB RAM, pull and use `qwen2.5:1.5b` the same way.

### Campus box: a bigger model on the school network

A school can run Ollama on a GPU desktop and point the laptop box at it.
Questions still never leave the building.

1. On the GPU desktop, install Ollama and pull the model:

   ```powershell
   ollama pull llama3.1:8b
   ```

2. Make Ollama listen on the network, then quit Ollama from the tray and open it again:

   ```powershell
   setx OLLAMA_HOST 0.0.0.0
   ```

3. When Windows Firewall asks, allow it on private networks only.
4. On the laptop, before starting the box, point it at the desktop:

   ```powershell
   $env:SNOWLINE_OLLAMA_HOST = "http://<desktop-ip>:11434"
   ```

   ```powershell
   $env:SNOWLINE_MODEL = "llama3.1:8b"
   ```

   ```powershell
   .venv\Scripts\python app.py
   ```

The startup line and the phone page show the model.

Ollama has no password, so keep port 11434 on the school network only and never forward it to the internet.

## Deploy the AWS side (Windows PowerShell)

Install the AWS CLI and SAM CLI, then sign in with an IAM user's access keys:

```powershell
winget install Amazon.AWSCLI
winget install Amazon.SAM-CLI
aws configure
```

Make two secrets, one for the laptop and one for the teacher:

```powershell
.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(24))"
```

Build and deploy from `infra/`:

```powershell
cd infra
sam build --use-container
sam deploy --guided
```

`--use-container` builds with Docker, because the Lambda runs Python 3.13.
If Python 3.13 is on your PATH as `python3.13`, plain `sam build` works too.

Answers for `sam deploy --guided`:

- Stack name `snowline-box`, region `ap-south-1` (or the one your credits are in).
- `SyncSecret` and `TeacherKey`: paste the two secrets.
- "has no authentication. Is this okay?": `y`.
  The Lambda checks the `x-snowline-key` header itself.
- Save arguments to the config file: `y`.
  `samconfig.toml` is in `.gitignore` because it can hold the secrets.

It creates one Lambda (arm64, 128 MB), one HTTP API (throttled to 10 requests a second), one pay-per-request DynamoDB table, one private S3 bucket, an IAM role for the Lambda and a log group kept for 7 days.
The role can write to the bucket but read back only `chapter.txt`.
At classroom scale it costs cents a month: the every-minute sync and chapter checks are about 90,000 small requests a month.

Then point the box at it, using `ApiUrl` from the deploy output:

```powershell
cd ..
$env:SNOWLINE_SYNC_URL = "https://<api-id>.execute-api.ap-south-1.amazonaws.com"
$env:SNOWLINE_SYNC_SECRET = "<your SyncSecret>"
.venv\Scripts\python app.py
```

To skip retyping, put those two `$env:` lines in `secrets.ps1` at the repo root (it is in `.gitignore`) and run `. .\secrets.ps1` before starting the box.

The teacher opens the `TeacherPage` URL from the deploy output and types the teacher key once.
To change the chapter, they paste it or pick a `.txt` file under "Today's chapter" and press Save chapter.
The box picks it up within a minute of being online.

After changing anything in `infra/`, run `sam build --use-container` and then `sam deploy` in `infra/` again.
`sam deploy` reuses the answers saved in `samconfig.toml`.

To remove everything later, empty the S3 bucket, then run `sam delete` in `infra/`.

## Check it works

```powershell
.venv\Scripts\python test_app.py
.venv\Scripts\python infra\test_handler.py
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:8000/status
```

Both test files run without Ollama or AWS: the model, the box's calls to AWS and boto3 are faked.

## Content credit

`content/chapter.txt` is a high-school chapter on photosynthesis, written for this project.
It covers the light-dependent reactions, the Calvin cycle, limiting factors, and C4 and CAM plants.
