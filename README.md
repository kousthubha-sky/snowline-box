# Snowline Box

An offline tutor for kids who are snowed in with no internet.
A Windows laptop runs a small local model and serves a web page over its own Wi-Fi hotspot.
Kids join that Wi-Fi on any phone, ask a question about one textbook chapter, and get a short answer that says which paragraph it came from.
Every question is kept on the laptop, and when the internet comes back it is pushed to AWS so the teacher can see what the kids asked.

Built for Winter Hacks 2026 (WeMakeDevs x AWS).

## How it works

```mermaid
flowchart LR
    phones["Kids' phones"] -- "hotspot Wi-Fi, no internet" --> box

    subgraph laptop["Laptop: works fully offline"]
        box["FastAPI + question queue"] --> agent["Strands Agents"] --> model["Ollama: llama3.2:3b"]
        box --> outbox[("SQLite outbox")]
    end

    outbox -- "every 60s, when online" --> api

    subgraph aws["AWS, deployed with SAM CLI"]
        api["API Gateway HTTP API"] --> fn["Lambda"]
        fn --> table[("DynamoDB: one item per question")]
        fn --> bucket[("S3: raw batches")]
    end

    teacher["Teacher's browser"] --> api
```

On the laptop (`app.py`):

- `content/chapter.txt` is split into paragraphs on blank lines.
- For each question, the 3 paragraphs that share the most words with it are picked (plain keyword overlap, no embeddings).
- A [Strands Agents](https://strandsagents.com) agent with the Ollama model provider answers from only those paragraphs, in 2 to 4 short sentences.
  If no paragraph matches, or the model finds no answer, the reply is "That's not in this chapter."
- Questions go into a queue with one worker, so the laptop runs one model call at a time and each phone sees "You're number N in line".
- Every answer is saved to a local SQLite outbox (`snowline.db`) with the kid's nickname, the paragraphs used and the time.
- When `SNOWLINE_SYNC_URL` and `SNOWLINE_SYNC_SECRET` are set, a sync job pushes unsynced rows to AWS every 60 seconds, 50 at a time, and marks them synced only after AWS accepts them.
- `static/index.html` is the phone page: one file, no CDNs, no external fonts.
  It asks for a nickname once, shows the answer with "From the chapter, paragraph N", the 10 most recent questions, and an Online/Offline badge with "Last synced".

On AWS (`infra/`):

- One Python Lambda behind an HTTP API.
- `POST /sync` needs the sync secret in the `x-snowline-key` header.
  It writes the raw batch to S3 and each question to DynamoDB (partition key `device`, sort key `asked_at`), so a resent batch overwrites itself instead of duplicating.
- `GET /` is the teacher page, and `GET /questions` (teacher key in the same header) returns the latest 100 questions and the most asked words.

## Run the box (Windows PowerShell)

Needs Python 3.11+ and [Ollama](https://ollama.com/download).

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
ollama pull llama3.2:3b
.venv\Scripts\python app.py
```

On startup it prints the addresses to open on a phone, for example `http://192.168.137.1:8000`.
The first time, Windows Firewall asks about Python: allow it on **private networks only**.

On a laptop with 8 GB RAM, use a smaller model:

```powershell
ollama pull qwen2.5:1.5b
$env:SNOWLINE_MODEL = "qwen2.5:1.5b"
.venv\Scripts\python app.py
```

### Phones on the laptop's Wi-Fi

1. Settings > Network & internet > Mobile hotspot, turn it on.
2. Phones join that hotspot.
3. Start the box, then open the address it prints on the phone (usually `http://192.168.137.1:8000`).

If Windows won't start the hotspot without internet, turn on a spare phone's hotspot with mobile data off, connect the laptop and the kids' phones to it, and open the laptop's IPv4 address from `ipconfig`.

### Settings

| Environment variable | Default | What it does |
| --- | --- | --- |
| `SNOWLINE_MODEL` | `llama3.2:3b` | Ollama model to answer with |
| `SNOWLINE_OLLAMA_HOST` | `http://localhost:11434` | Where Ollama runs |
| `SNOWLINE_DB` | `snowline.db` next to `app.py` | The local outbox |
| `SNOWLINE_SYNC_URL` | not set (sync off) | `ApiUrl` from `sam deploy` |
| `SNOWLINE_SYNC_SECRET` | not set (sync off) | The `SyncSecret` you chose at deploy |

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
At classroom scale it costs cents a month: the every-minute sync check is about 45,000 small requests a month.

Then point the box at it, using `ApiUrl` from the deploy output:

```powershell
cd ..
$env:SNOWLINE_SYNC_URL = "https://<api-id>.execute-api.ap-south-1.amazonaws.com"
$env:SNOWLINE_SYNC_SECRET = "<your SyncSecret>"
.venv\Scripts\python app.py
```

To skip retyping, put those two `$env:` lines in `secrets.ps1` at the repo root (it is in `.gitignore`) and run `. .\secrets.ps1` before starting the box.

The teacher opens the `TeacherPage` URL from the deploy output and types the teacher key once.

To remove everything later, empty the S3 bucket, then run `sam delete` in `infra/`.

## Check it works

```powershell
.venv\Scripts\python test_app.py
.venv\Scripts\python infra\test_handler.py
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:8000/status
```

Both test files run without Ollama or AWS: the model and boto3 are faked.

## Content credit

`content/chapter.txt` is currently a short sample on nutrition in plants, written for this project for testing.
Replace it with the real chapter (paragraphs separated by blank lines) and credit its source here.
