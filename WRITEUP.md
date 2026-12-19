# Snowline Box: an offline tutor for snowed-in kids

## Problem

In snowbound mountain areas, schools close for weeks every winter.
Many kids are home with no reliable internet, so online learning tools don't reach them.
A homework question waits until school reopens, and the teacher never learns where the class got stuck.

## What I built

Snowline Box turns one laptop into an offline tutor for one textbook chapter.
The laptop runs a small AI model and shares its own Wi-Fi.
Kids join on any phone and ask questions in a web page.
Each answer is short, uses only the chapter, and says which paragraph it came from.
Every answered question is saved, and when the laptop gets internet again they go to AWS, where the teacher sees what the class asked.

<!-- Screenshot: phone page showing an answer with "From the chapter, paragraph N" -->

## How it works

```mermaid
flowchart LR
    phones["Kids' phones"] -- "local Wi-Fi, no internet" --> box
    subgraph laptop["Laptop, offline"]
        box["FastAPI + queue"] --> agent["Strands Agents + Ollama"]
        box --> outbox[("SQLite outbox")]
    end
    outbox -- "when online" --> api["API Gateway"] --> fn["Lambda"]
    fn --> table[("DynamoDB")]
    fn --> bucket[("S3")]
    teacher["Teacher"] --> api
```

- Each question picks the 3 chapter paragraphs that share the most words with it.
- A Strands Agents agent running llama3.2:3b in Ollama answers from only those paragraphs, in 2 to 4 sentences for a 12-year-old.
  A question the chapter doesn't cover gets "That's not in this chapter."
- A queue runs one model call at a time, so a normal laptop copes, and each phone sees "You're number N in line."
  I tested it with 3 questions sent at the same moment.
- Every answer goes into a SQLite outbox with the kid's nickname, the paragraphs used and the time.
- Every 60 seconds the box pushes unsynced rows to AWS, 50 at a time, marking them synced only after AWS accepts them.
  The phone page shows Online or Offline and "Last synced".

## Where AWS fits

- **Strands Agents**, AWS's open-source agent SDK, runs the tutor on the laptop, offline, through its Ollama provider.
- **API Gateway** (HTTP API) is the single entry point, throttled to 10 requests a second to cap the bill.
- **Lambda** (Python, arm64, 128 MB) checks the laptop's shared secret before saving a batch.
  It also serves the teacher page: the latest 100 questions and the most asked words, behind a separate teacher key.
- **DynamoDB** stores one item per question, keyed by device and time, so a batch sent twice overwrites itself instead of duplicating.
- **S3** keeps every raw batch as a JSON file, an exact record of what arrived.
- **SAM CLI** deploys all of it from one template.

Everything is pay-per-use, so a classroom costs a few cents a month.

## What's next

- More chapters, added by teachers.
- Local languages.
- A Raspberry Pi box instead of a laptop.
- Practice quizzes built from the chapter.

## AI tools used

I used Claude Code to scaffold the project and write most of the code, from the server and phone page to the SAM template, Lambda and offline tests.
I wrote the build plan and the prompt for each step, chose what to cut, and approved every AWS change before it ran.
