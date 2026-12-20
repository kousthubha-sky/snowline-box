# Snowline Box: an offline tutor for snowed-in students

## Problem

In snowbound and remote areas, the internet can go down for days or weeks every winter.
Students are stuck with no reliable connection, so online learning tools don't reach them.
A homework question waits until the internet or the school is back, and the teacher never learns where the class got stuck.
I built it for high schoolers because they usually have phones, and many schools let them use them on campus.

## What I built

Snowline Box turns one laptop into an offline tutor for one high-school textbook chapter.
The laptop runs a small AI model and shares its own Wi-Fi.
Students join on any phone and ask questions in a web page.
It works wherever students gather with no internet, such as a school, a hostel or a community room.
When the chapter covers a question, the short answer uses only the chapter and says which paragraph it came from.
Any other question gets a short general answer, clearly labelled as not from the chapter.
Every answered question is saved, and when the laptop gets internet again they go to AWS, where the teacher sees what the class asked.
On the same AWS page the teacher can set a new chapter each day, and the box downloads it the next time it is online.

<!-- Screenshot: phone page showing an answer with "From the chapter, paragraph N" -->

## How it works

```mermaid
flowchart LR
    phones["Students' phones"] -- "local Wi-Fi, no internet" --> box
    subgraph laptop["Laptop, offline"]
        box["FastAPI + queue"] --> agent["Strands Agents + Ollama"]
        box --> outbox[("SQLite outbox")]
    end
    agent -. "or on the school network" .-> campus["Campus GPU desktop: Ollama, bigger model"]
    outbox -- "when online" --> api["API Gateway"] --> fn["Lambda"]
    fn --> table[("DynamoDB")]
    fn --> bucket[("S3")]
    teacher["Teacher"] --> api
    api -- "today's chapter, when online" --> box
```

- Each question picks the 3 chapter paragraphs that share the most words with it.
- A Strands Agents agent running llama3.2:3b in Ollama answers from only those paragraphs, in 2 to 4 sentences for a high school student.
- If the chapter doesn't cover the question, a second call answers it in general, labelled "General answer, not from the chapter."
  It knows the chapter's title, and for "what can I ask?" it also gets the chapter's outline, so it suggests real chapter questions.
- The phone page names the chapter and lists its paragraphs by first sentence, so students can see what it covers.
  Tapping a cited paragraph opens it, so students can check the answer against the text.
- The phone page shows which model is answering (`Tutor: <model>`).
- A queue runs one model call at a time, so a normal laptop copes, and each phone sees "You're number N in line."
  I tested it with 3 questions sent at the same moment.
- Every answer goes into a SQLite outbox with the student's nickname, the chapter, the paragraphs used and the time.
- Every 60 seconds the box pushes unsynced rows to AWS, 50 at a time, marking them synced only after AWS accepts them.
  The phone page shows Online or Offline and "Last synced".
- The teacher pastes the next chapter on the AWS page or picks a `.txt` file, and AWS checks its format before saving it.
- After each sync the box asks for the chapter, saying which version it already has, so an unchanged chapter is never downloaded again.
  A new one is saved and swapped in without a restart, and questions already in line are still answered on the chapter they were asked about.

## Scales with the hardware

The software is the same on every box, and the model is one setting.
A bigger machine just runs a bigger model.
A school can run Ollama on a GPU desktop on the school network and point the box at it with two existing settings, `SNOWLINE_OLLAMA_HOST` and `SNOWLINE_MODEL`.
Questions still never leave the building.

| Box | Model | Answer time |
| --- | --- | --- |
| 16 GB laptop, 4 GB GPU (our demo) | `llama3.2:3b` | about 2 seconds |
| Same laptop (our demo) | `qwen3.5:9b` | about 12 seconds, fuller answers |
| Desktop with an 8 GB+ GPU | `llama3.1:8b` | not tested yet |
| Desktop with a 16 GB+ GPU | `qwen2.5:14b` | not tested yet |

The demo switches between the two laptop models with one setting, and the phone page shows which one is answering.
The 9B model is slow on the laptop because most of it runs on the CPU.
A desktop GPU with enough memory keeps the whole model on the GPU.

## Where AWS fits

- **Strands Agents**, AWS's open-source agent SDK, runs the tutor on the laptop, offline, through its Ollama provider.
- **API Gateway** (HTTP API) is the single entry point, throttled to 10 requests a second to cap the bill.
- **Lambda** (Python, arm64, 128 MB) checks the laptop's shared secret before saving a batch.
  It also serves the teacher page, behind a separate teacher key: the latest 100 questions with the chapter each was about and general answers marked, the most asked words, and a box to set today's chapter.
- **DynamoDB** stores one item per question, keyed by device and time, so a batch sent twice overwrites itself instead of duplicating.
- **S3** keeps every raw batch as a JSON file, an exact record of what arrived.
  It also holds today's chapter, which the box fetches with an ETag check, so it downloads it only when it changes.
- **SAM CLI** deploys all of it from one template.

Everything is pay-per-use, so a classroom costs a few cents a month.

## What's next

- Test the campus box on a real GPU desktop with 8B to 14B models, for harder subjects and college courses.
- More chapters and subjects, with students picking the chapter.
- Local languages.
- A Raspberry Pi box for the smallest schools.
- Practice quizzes built from the chapter.

## AI tools used

I used Claude Code to scaffold the project and write most of the code, from the server and phone page to the SAM template, Lambda and offline tests.
I wrote the build plan and the prompt for each step, chose what to cut, and approved every AWS change before it ran.
