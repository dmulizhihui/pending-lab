# Pending Lab

**A Kubernetes triage agent that has to show its evidence.** When a pod stays Pending, the agent can inspect events or logs, return a supported cause and suggest a read-only check. What if a tool tells the truth about the wrong pod?

[Replay the traces](https://dmulizhihui.github.io/pending-lab/) · [Watch the 31-second demo](https://dmulizhihui.github.io/pending-lab/pending-lab.mp4) · [View Sentry captures](docs/sentry/) · [Get all 108 runs](docs/runs.json)

The browser replays recorded runs on synthetic snapshots. No login, model download, analytics or cluster access is needed. The Python agent actually runs a local model. Only the fixed question, pod summary, routing instructions and relevant evidence can enter its messages. Scenario names and the grading key stay out of the prompt.

## Start with one incident

Open [Reused name, repeat 3](https://dmulizhihui.github.io/pending-lab/?case=reuse&repeat=3#workbench). Select the first policy's `read_events` step and then its report. The caller asked for `lab/worker-0`. E1 describes CPU pressure and belongs to `pod-c2`. The current pod is `pod-c3`. It owns E2, the taint warning. All policies share a final citation check that blocks the original model's stale attribution.

| Routing | Captured trace ID | Outcome |
|---|---|---|
| [Logs first](docs/sentry/before.jpg) | `7d4ed6b6e46c4fbb86009ff6f7bc639d` | Three chats. The last one cites E1. 863 tokens. |
| Gate logs only | `cd7b934809dd440ba5fee9fd7a8e08fd` | The impossible probe goes away. The response is unknown. 554 tokens. |
| [UID first](docs/sentry/after.jpg) | `9242f793b1334f2d9167607392fdd576` | One current row reaches the model. It says taint and the runtime cites E2. 90 tokens. |

Try [Stalled init](https://dmulizhihui.github.io/pending-lab/?case=init&repeat=1#workbench) to see why logs remain available to a started container. Try [Expired evidence](https://dmulizhihui.github.io/pending-lab/?case=expired&repeat=3#workbench) to see when to skip inference altogether. A Pending pod can be waiting for placement or for a container to start. See the [Kubernetes pod lifecycle](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/).

## Check the experiment offline

Use Python 3.11+ in a virtual environment. Install the pinned Sentry SDK first. No model, credentials, active project or paid API is needed to verify the capture.

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m pending_lab.score docs/runs.json
python -m http.server 8070 --bind 127.0.0.1 --directory docs
```

Visit [the local replay](http://127.0.0.1:8070/) while the last command is running. The scorer checks the full case, policy and repeat matrix. It feeds the captured decisions back through the router, recomputes evidence, verdicts and token totals, then verifies aggregate scores. It checks internal consistency. The Sentry screenshots give a second view of the highlighted runs. The JSON is a local run export with decisions, arguments, observations, timing and IDs.

## Reproduce the batch

1. Obtain [llama.cpp b12977](https://github.com/ggml-org/llama.cpp/releases/tag/b12977) and [Qwen3-4B, Q4_K_M](https://huggingface.co/Qwen/Qwen3-4B-GGUF/tree/bc640142c66e1fdd12af0bd68f40445458f3869b). The model file used here had SHA-256 `7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5`.
2. Keep the model and a private single-line server key file outside the repository. Point `--api-key-file` at that file. In the client shell, set `PENDING_LAB_MODEL_KEY` to the same value privately. Avoid placing credentials in command arguments or the docs directory. The following server options are shown with POSIX line breaks. On Windows, pass them on one line.

```sh
llama-server -m Qwen3-4B-Q4_K_M.gguf -a Qwen3-4B \
  --host 127.0.0.1 --port 18795 --api-key-file model-key.private \
  -c 8192 -np 1 --jinja --reasoning off --no-warmup --no-webui \
  --no-agent --no-cors-credentials --cors-origins http://127.0.0.1:18795
```

3. In the client shell, run one case or the full comparison from the repository root. Choose an unused output path for each batch.

```sh
python -m pending_lab reuse --policy legacy
python -m pending_lab reuse --policy bound
python -m pending_lab reuse --policy grounded
python -m pending_lab --batch --save my-run.private
python -m pending_lab.score my-run.private
python -m pending_lab.transition
```

The capture used Windows, Python 3.13, an RTX 4060 with Vulkan and additional server flags `--device Vulkan0 -ngl 99`. The client requested constrained JSON, temperature 0, seed 17, a 96-token output budget, disabled thinking and `cache_prompt=false`. The server's usage counters supply the token figures. Hardware, server state and builds can change choices even at temperature 0. In the [video transcript](docs/terminal.json) the old model cites E1 again but calls it an init problem. Both video runs were recorded separately from the 108 scored runs.

### Optional Sentry traces

Set `PENDING_LAB_DSN` privately for your own Sentry project. Explicitly add `--send` to one case, a batch or the separate transition experiment. Omit it to stay local. Check your project's quota before sending a batch.

```sh
python -m pending_lab reuse --policy grounded --send
```

The [instrumentation](pending_lab/trace.py) uses [sentry-sdk 3.1.0](https://pypi.org/project/sentry-sdk/3.1.0/). Each run gets a fresh agent root. Its spans share a conversation ID and `lab.run`. A `gen_ai.chat` span records messages, response and input/output token counts. A `gen_ai.execute_tool` span records the read-only arguments and result. A failed probe marks the span as an error even when the router recovers. The root holds the checked report. Inspect AI Agents Overview and the trace's Agent Activity view.

The opt-in sender includes synthetic prompts and results. Automatic integrations are off. Never feed it real incidents, secrets or cluster logs. Model calls go to a fixed loopback address. The model's allowed outputs are enums. There is no shell tool or cluster write path.

## Results and limits

| Routing | Matches | Returned unknown | Probe errors | Tool calls | Model calls | Tokens | Median time |
|---|---:|---:|---:|---:|---:|---:|---:|
| Logs first | 3/36 | 28 | 27 | 62 | 98 | 26,424 | 1,330 ms |
| Gate logs only | 7/36 | 36 | 0 | 29 | 65 | 16,369 | 1,002 ms |
| UID first | 36/36 | 9 | 0 | 41 | 36 | 3,029 | 339 ms |

- [Sentry totals](docs/sentry/counts.jpg) match the local export. The comparison ran on 2026-12-14 from 07:03 to 07:04 UTC. Setup probes, the CLI demo and the two follow-up traces are separate.
- The first six fixtures informed prompt design. The extra six use the same small vocabulary with changes to phrasing, ordering and available evidence. All three repeats share a fixture. Each policy takes each ordinal position once per case. Times measure agent work with a loaded model, excluding startup and the final telemetry flush.
- Scoring requires the correct cause and evidence text for the current UID. An expected abstention requires a lookup of events and no citation. Of the final policy's 36 matches, 27 were supported diagnoses and nine were correct abstentions. Six runs needed no model calls. Affinity is deliberately out of vocabulary.
- The original prompt favors logs and its combined schema asks for an action, cause and citation. It is a deliberately small and fallible baseline. Gating logs changes just the offered actions. The final policy also filters by UID, skips forced choices, classifies one observation at a time, changes the prompt and vocabulary, binds the citation at runtime and abstains on conflicting labels within one lookup. This experiment cannot assign the gains to one change. It does not predict accuracy on real clusters.

## A case that broke the repair

In a [separate follow-up](docs/transition.json), the same pod first failed scheduling, got a node and then failed to pull its image. The [UID-only trace](docs/sentry/same-uid.jpg) classified both warnings but abstained because the labels conflicted. The [node-aware trace](docs/sentry/same-node.jpg) retired the obsolete scheduling failure and returned image with E3. The extra rule is now on by default in the grounded path. It changes no recorded choice in the initial 108 runs. These two additional traces cover a single counterexample.

The router still uses a single snapshot. It cannot resolve every stale warning, infer chronology from delivery order, or represent every cause. A cluster deployment would require trustworthy object identifiers, time windows, access controls and redaction.

Built by Zhihui Li with OpenAI Codex assistance on implementation, tests and writing. The model and runtime come from Qwen and llama.cpp. The Sentry screenshots show this project's synthetic telemetry. No model weights, production traces or credentials are included.
