# Share: one model name for your team

`./kit share` runs a small router on this machine. Your team's apps talk to one address with one model name, for
example `hdx-fast`. The router sends each request on to one of your servers and passes the answer back as it comes.
The servers can be instances of the kit on this machine and Strata servers on other machines.

```
   Pi, other apps  ──>  router on server1, port 8100, model "hdx-fast"
                          ├─>  server1: the kit's instance (one engine, or a router of 2+2 or 1+3 cards)
                          └─>  server2: Strata on its own card
```

It is plain Python with no extra packages, like the rest of the kit. It runs on the server's own Python 3.6.

## Why not LiteLLM

The router keeps each conversation on one server. A coding agent like Pi sends the whole conversation with each
turn. The server that read the last turn still holds it in its cache and reads only the new part. Any other server
has to read the whole conversation again. At 100K tokens that takes about 2 minutes on one A16 card (829 tok/s,
reported from the server).

LiteLLM's default routing ("simple-shuffle") picks a server at random for each request. Most turns then land
on a server that does not hold the conversation. That is the likely reason it felt slow. LiteLLM also does work of its
own on every request: it counts the prompt's tokens, writes logs and rebuilds the stream piece by piece. This is
reasoning, not a measurement: the kit did not see your LiteLLM setup. To check it, look at the server's own Monitor
page: when its requests show "reused" near 0 on later turns, the turns did not find their cache.

## Set it up on server1

1. Start what server1 serves (one of the two modes, below). Note its port (the recipe's is 8087).
2. Make sure server2 answers from server1: `curl http://<server2>:<port>/health`.
3. Write the router's config, add both servers, make a key for each teammate, start it:

```sh
./kit share init --model hdx-fast --port 8100
./kit share server add server1 http://127.0.0.1:8087
./kit share server add server2 http://<server2>:<port>        # add --key-file FILE if server2 wants a key
./kit share key add alice
./kit share key add bob
./kit share start --background
./kit share check                                             # one short request through the router
./kit share status
```

The **Share** page of `./kit ui` does the same with buttons. It also shows each server's state and the last
requests: who sent them, which server took them, and how much of each prompt the server had in its cache.

Pick a port your network lets through to server1. Without root you cannot open a new one in the firewall. The port
LiteLLM used works once LiteLLM is stopped (`--port 4000`, its default).

The router stops when server1 restarts. Start it again with `./kit share start --background`. Its config, with the
keys, is in `out/share/share.json` (only you can read it, git ignores it, sync files never carry it). Its log is
`out/share/share.log`: one line per request.

## The two modes

The router does not care how server1 runs its cards. Each address is one server, also when it is a router of the kit
with several engines: the router reads its engines and slots from the server itself. You switch modes on server1 only.

| Mode | On server1 | Context for the team |
|---|---|---|
| 1: 2 + 2 cards, and server2 | `./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --layout 2+2 --instance qwen4-2-2`, then `./kit serve start qwen4-2-2` | 128K: server2 has 128K, the 2+2 engines 256K |
| 2: 1 + 3 cards, and server2 | `./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --layout 1+3 --instance qwen4-1-3`, then `./kit serve start qwen4-1-3` | 128K: the 1+3 layout has 128K on both engines |

Both layouts answer on port 8087, so the router's config stays the same. Stop one instance before you start the
other (`./kit serve stop qwen4-2-2`). While server1 restarts, the router sends everything to server2.

Mode 2 also works as two instances on two ports: `--variant 3gpu --instance qwen4-3gpu` on 8087 (256K) and
`--variant 1gpu --instance qwen4-1gpu --port 8088`. Add the second one as its own server
(`./kit share server add server1b http://127.0.0.1:8088`). A server that is not running is shown as down and gets no
requests.

The kit has no measurement of the team's speed in either mode. Try both with your team's real work and compare the
Share page's request list.

## Give Pi the model

For each teammate, print their Pi config. It has the router's address, their key and the model:

```sh
./kit share pi alice --address <server1's address>
```

```json
{
  "providers": {
    "hdx": {
      "baseUrl": "http://<server1>:8100/v1",
      "api": "openai-completions",
      "apiKey": "sk-hdxfast-…",
      "compat": {"supportsDeveloperRole": false, "supportsStore": false, "maxTokensField": "max_tokens",
                 "supportsUsageInStreaming": true},
      "models": [{"id": "hdx-fast", "name": "hdx-fast", "reasoning": true, "input": ["text"],
                  "contextWindow": 131072, "maxTokens": 32768,
                  "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}]
    }
  }
}
```

They put it in `~/.pi/agent/models.json` (or add the `hdx` provider to the one they have). Then they choose the model
in Pi with `/model`, or start it with `pi --model hdx/hdx-fast`. The format follows Pi's own documentation
(models-configuration.md). The kit did not run Pi.

`contextWindow` is the smallest context of your servers, so that every server can take every conversation. Pi
compacts a conversation before it gets that long. If you set it larger, conversations above 128K go only to the
servers that have room for them.

The servers answer with their own model name (`qwen4-35b-a3b`). Pi does not mind. To have them answer `hdx-fast`, add
`"aliases": ["hdx-fast"]` to an instance's config and restart it.

## How the router chooses

For each server it estimates when the answer would be done:

```
time = (prompt tokens the server does not hold) / its read speed  +  500 tokens / its answer speed
```

Both parts get 50 % slower for each request already running on each of the server's engines. When all its slots
are busy, the time grows by one more answer. The fastest one wins.

- A conversation's next turn finds its earlier turns on the server that read them, so it goes back there. Moving a
  100K-token conversation costs minutes, so it moves only when its server is down or far busier than the others.
- A new conversation, or a short one, goes to the server that is free and fast.
- The speeds come from each server's `/metrics` (Strata's own figures of the last requests). Until a server has
  answered a few requests, the router plans with 800 tok/s reading and 50 tok/s answering. `--prefill` and `--decode`
  on `server add` set them by hand.
- The router remembers which messages it sent where (a hash of each message, about 200,000 of them). It does not see
  the servers' caches. When a server starts again, the router forgets what that server held.
- A prompt longer than a server's context does not go there. When a server answers that a prompt is too long for its
  context, the router tries a server with a larger one.
- A server that does not answer, or answers 502, 503 or 504 before anything reached the app, is skipped. The request
  goes to the next one. The router asks every server how it is every 2 seconds.
- An app that closes its connection ends the request on the server too.

## Keys

Each teammate gets their own key (`./kit share key add <name>`). The router shows who sent each request.
`./kit share key remove <name>` refuses that key within 2 seconds. With no key in the config, anyone who can reach
the port may use the router. The router checks `Authorization: Bearer <key>` and `x-api-key: <key>` (the OpenAI and
the Anthropic way).

Traffic is plain http. Use it on a network you trust.

The kit's instances listen on the whole network on their own port, with no key. A teammate could use them directly
and skip the router. To stop that, set `"host": "127.0.0.1"` in the instance's config
(`<data>/configs/<instance>.json`) and restart it. The router runs on the same machine and still reaches it.

## Commands

| Command | What it does |
|---|---|
| `./kit share init [--model NAME] [--port N] [--host H] [--context N] [--force]` | write the config (default `hdx-fast`, port 8100, the whole network) |
| `./kit share server add NAME URL [--key-file F] [--prefill N] [--decode N]` | a server behind the name; again with the same name changes it |
| `./kit share server add NAME --instance INST` | an instance of the kit on this machine: its port and its key |
| `./kit share server remove NAME` | requests running there finish |
| `./kit share key add NAME` / `key remove NAME` / `key list` | the teammates' keys (`list` masks them) |
| `./kit share start [--background]` / `stop` | the router (the servers keep running when it stops) |
| `./kit share status [--json]` | the servers, their state, the last requests |
| `./kit share check [--as NAME]` | one short request through the router |
| `./kit share pi NAME [--address HOST]` | the teammate's Pi config |
| `./kit share log` | the end of the router's log |

A running router takes a changed config (servers, keys) within 2 seconds. Requests that are running go on.

## What was tested

Everything here ran on the laptop, not on the A16 or A2 cards. The details are in [TESTED.md](TESTED.md).

- In front of stand-in servers with different speeds, contexts and slots: conversations stayed on their server
  (4 conversations of 6 turns, two at a time), later turns found 100 % of their earlier turns in the cache, a
  150K-token prompt went to the 256K server, a stopped server and a 503 were skipped, a server that wants another key
  was shown as such, a changed config was taken while it ran, an app that left ended the server's request, and curl's
  large and chunked bodies came through. The same on Python 3.6 and 3.11.
- In front of two real Strata servers (0.2.30, mock engine): `/v1/chat/completions`, `/v1/messages` and
  `/v1/responses`, streamed and not, and `/v1/messages/count_tokens` gave the same answer as sent directly (ids and
  times aside). A prompt too long for the context got the server's own 400.
- What the router adds, measured there (laptop, router on Python 3.6 and 3.11, four runs, median of 6 each): the
  first bytes of a stream came 0.8 to 1.5 ms later than directly. A stream of 2,000 tokens took the same time both
  ways (5.6 to 5.7 s).
- 24 streams at once (stand-ins, 2,000 fast tokens each) all came through whole. The router used about 45 µs of
  CPU per token with one stream and about 120 µs with 24 at once. At 10 streams of 60 tok/s that is under a tenth of
  one core.

Not tested: Pi itself, the real servers, and long runs.
