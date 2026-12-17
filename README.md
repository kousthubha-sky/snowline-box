# Snowline Box

An offline tutor for kids who are snowed in with no internet.
A Windows laptop runs a small local model and serves a web page over its own Wi-Fi hotspot.
Kids join that Wi-Fi on any phone, ask a question about one textbook chapter, and get a short answer that says which paragraph it came from.

Built for Winter Hacks 2026 (WeMakeDevs x AWS).

## How it works

- `app.py` is a FastAPI server bound to `0.0.0.0:8000`.
- `content/chapter.txt` is split into paragraphs on blank lines.
- For each question, the 3 paragraphs that share the most words with it are picked (plain keyword overlap, no embeddings).
- A [Strands Agents](https://strandsagents.com) agent with the Ollama model provider answers from only those paragraphs, in 2 to 4 short sentences.
- If no paragraph matches, or the model finds no answer, the reply is "That's not in this chapter."
- `static/index.html` is the phone page: one file, no CDNs, no external fonts, works with no internet.

## Setup (Windows PowerShell)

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

Settings (environment variables):

| Name | Default |
| --- | --- |
| `SNOWLINE_MODEL` | `llama3.2:3b` |
| `SNOWLINE_OLLAMA_HOST` | `http://localhost:11434` |

## Check it works

```powershell
Invoke-RestMethod http://localhost:8000/health
Invoke-RestMethod http://localhost:8000/ask -Method Post -ContentType application/json -Body '{"question":"Why are leaves green?"}'
.venv\Scripts\python test_retrieval.py
```

## Phones on the laptop's Wi-Fi

1. Settings > Network & internet > Mobile hotspot, turn it on.
2. Phones join that hotspot.
3. Start the server, then open the address it prints on the phone (usually `http://192.168.137.1:8000`).

If Windows won't start the hotspot without internet, turn on a spare phone's hotspot with mobile data off, connect the laptop and the kids' phones to it, and open the laptop's IPv4 address from `ipconfig`.

## Content credit

`content/chapter.txt` is currently a short sample on nutrition in plants, written for this project for testing.
Replace it with the real chapter (paragraphs separated by blank lines) and credit its source here.
