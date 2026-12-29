# Running IT Assistant locally

Start in an empty directory on a machine with Git, Python 3.12 and Docker with the Compose plug-in (2.30 or later). These commands were tested on macOS with Apple silicon. The initial download needs internet access to GitHub, Hugging Face, Docker and the package registries. Allow space for the six images and environments in addition to about 6 GB of model files. Keep port 8501 free.

## 1. Start the application

```sh
git clone -b thesis-v2 https://github.com/CoetBoet68/thesis-infra.git
python3.12 thesis-infra/local/stack.py up
```

The script checks the six revisions in [revisions.json](https://github.com/CoetBoet68/thesis-infra/blob/thesis-v2/local/revisions.json). It clones the services alongside thesis-infra and builds each image from its tracked files. It checks the hashes of the model files before starting the services. A modified checkout or an unexpected revision stops the build. Use a new directory if you already have local changes.

Open [the workspace](http://localhost:8501) and sign in as `reviewer@example.org`. Read the generated password locally from `thesis-infra/local/.state/password`. Keep the entire `.state` directory private. Only the workspace port is published on the loopback interface. PostgreSQL holds the local account and chats. Caddy verifies the client certificate on the private service connections. This setup uses no production keys or provider accounts.

## 2. Check the running services

The start command runs this check automatically. Run it again from the same directory to test the running application.

```sh
python3.12 thesis-infra/local/stack.py check
```

The interface checks the health of the API, history service and three models over mutual TLS. For “Show the comments on Jira issue CAT-836”, BERT should predict `jira_context` and the mapper should select `comments` with argument `CAT-836`. Qwen receives a sample response in place of a live Jira record. The check requires a non-empty answer. A second request signs in, creates a chat, receives a streamed reply, reads the saved messages and deletes the test chat.

If a service fails to start, check Docker's memory allocation, available disk space and the port. Run `up` again to renew the two-day certificates. The `down` command stops the containers and keeps the database volume. Keep the checkout in place so the same volume and local credentials are used next time.

## 3. Check the recorded results

Run the following commands in the directory containing the seven repositories. Stopping the application frees memory for the independent model runs. Each service verifies its own files and computes the recorded results. Check for six “All checks passed.” messages before continuing.

```sh
python3.12 thesis-infra/local/stack.py down
for s in bert mappers llm api history fe
do
  (cd "thesis-$s" && python3.12 -m venv .venv &&
   . .venv/bin/activate &&
   python -m pip install -r evaluation/requirements-test.txt &&
   python -B evaluation/reproduce.py) || break
done
```

| Repository | Results | Test packages |
| --- | --- | --- |
| [thesis-bert](https://github.com/CoetBoet68/thesis-bert/tree/thesis-v2/evaluation) | Table 24 and the 1,200-request test | [Checks](https://github.com/CoetBoet68/thesis-bert/blob/thesis-v2/evaluation/requirements-test.txt) · [Inference](https://github.com/CoetBoet68/thesis-bert/blob/thesis-v2/evaluation/requirements-inference.txt) |
| [thesis-mappers](https://github.com/CoetBoet68/thesis-mappers/tree/thesis-v2/evaluation) | Tables 25 and 28, field accuracy and power | [Checks](https://github.com/CoetBoet68/thesis-mappers/blob/thesis-v2/evaluation/requirements-test.txt) · [Inference](https://github.com/CoetBoet68/thesis-mappers/blob/thesis-v2/evaluation/requirements-inference.txt) |
| [thesis-llm](https://github.com/CoetBoet68/thesis-llm/tree/thesis-v2/evaluation) | Table 29, answer quality and meeting notes | [Checks](https://github.com/CoetBoet68/thesis-llm/blob/thesis-v2/evaluation/requirements-test.txt) · [Inference](https://github.com/CoetBoet68/thesis-llm/blob/thesis-v2/evaluation/requirements-inference.txt) |
| [thesis-api](https://github.com/CoetBoet68/thesis-api/tree/thesis-v2/evaluation) | Figure 29 and Table 26, with and without the mapper | [Dependencies](https://github.com/CoetBoet68/thesis-api/blob/thesis-v2/evaluation/requirements-test.txt) |
| [thesis-history](https://github.com/CoetBoet68/thesis-history/tree/thesis-v2/evaluation) | Figure 30, follow-ups and the cost of saving a turn | [Dependencies](https://github.com/CoetBoet68/thesis-history/blob/thesis-v2/evaluation/requirements-test.txt) |
| [thesis-fe](https://github.com/CoetBoet68/thesis-fe/tree/thesis-v2/evaluation) | Figure 35 and Table 27, response time and throughput | [Dependencies](https://github.com/CoetBoet68/thesis-fe/blob/thesis-v2/evaluation/requirements-test.txt) |

The API comparison removes the mapper. The history comparison omits the preceding message. The interface checks recalculate latency and throughput from the recorded requests. A new measurement on another machine will depend on its hardware, load and provider connections.

## 4. Generate new predictions

Install the model packages in the environments created above. Building llama-cpp-python may require a C++ compiler and CMake. The three inference scripts verify the downloaded files and write their outputs to new directories. The default cache is `~/.cache/it-assistant/thesis-v2`. For a different cache, set `REVIEW_MODEL_CACHE` for the stack and use the same path with `--cache` for each inference command.

```sh
req=evaluation/requirements-inference.txt
for s in bert mappers llm
do
  (cd "thesis-$s" && .venv/bin/pip install -r "$req") || break
done
```

### Intent classification

```sh
(cd thesis-bert && .venv/bin/python -B evaluation/inference.py \
  --out fresh)
```

Open `thesis-bert/fresh/classification.json` to compare the three trained classifiers and two baselines. BERT classified 1,135 of 1,200 requests correctly, with a macro F1 score of 0.946. The next command uses the classes just generated.

### API mapping

```sh
cd thesis-mappers
.venv/bin/python -B evaluation/inference.py --out fresh \
  --intent ../thesis-bert/fresh/intent.jsonl
cd ..
```

In `thesis-mappers/fresh/results/mapping.csv`, select the 900 rows with condition `deployed`. There were 815 correct endpoints and 544 complete matches. Summing `fields` and dividing by the sum of `total_fields` gives 993/1,500 or 66.2% for Table 28. Compare the rows with and without the adapter, expected intent or missing intent.

### Response generation

```sh
(cd thesis-llm && .venv/bin/python -B evaluation/inference.py \
  --out fresh)
```

Compare the four models in `thesis-llm/fresh/run/summary.json`. On the 300 questions, 261 answers passed the record check using Qwen2.5 and 286 using its adapter. Each model also processes 60 controls. Check the separate challenge in `fresh/run/safety.json` before drawing conclusions about the adapter.

Each model repository writes `fresh/differences.json`. Inspect any differences against the recorded predictions. Hardware and library versions can affect output. For a second run, change every instance of `fresh`, including the mapper input path, to a new directory name.

### Repeating the separate Qwen challenge on the CPU

The main comparison used Metal on macOS. The follow-up used four CPU threads. The default macOS command above also runs the follow-up on Metal. Its counts can differ even when all 1,440 replies from the main comparison match. The file `differences.json` covers the main comparison and its 60 controls per model. Compare the follow-up separately.

Run this block from the parent directory after the Qwen test. It reuses the downloaded weights, keeps the two runs apart and compares the new summary with the original. Use a new directory name in place of `challenge-cpu` when repeating the check.

```sh
(
  set -e
  cd thesis-llm
  export ANSWER_WORK="$PWD/challenge-cpu"
  mkdir "$ANSWER_WORK"
  ln -s "$PWD/fresh/run/weights" "$ANSWER_WORK/weights"
  ln -s "$PWD/fresh/run/workspace.gguf" "$ANSWER_WORK/workspace.gguf"
  for m in released adapted
  do
    .venv/bin/python -B evaluation/answers/challenge.py "$m" --layers 0
  done
  .venv/bin/python -B evaluation/answers/audit_safety.py \
    --source "$ANSWER_WORK" > "$ANSWER_WORK/safety.json"
  diff -u evaluation/answers/challenge/summary.json "$ANSWER_WORK/safety.json"
)
```

The two tests measure different outcomes. On the 96 questions about supplied records, the original model passed 81 and the adapter passed 92. On the 160 other checks the original passed 155 and the adapter passed 123. A matching summary produces no output from `diff`.
