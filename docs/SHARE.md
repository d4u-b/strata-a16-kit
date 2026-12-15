# Share: one model name for your team

`./kit share` runs a small router on this machine. Your team's apps talk to one address with one model name, for
example `hdx-fast`. The router sends each request on to one of your servers and passes the answer back as it comes.
The servers can be instances of the kit on this machine, Strata servers on other machines, and llama.cpp's
`llama-server`.

```
   Pi, other apps  ──>  router on server1, port 8100, model "hdx-fast"
                          ├─>  server1: the kit's instance (one engine, or a router of 2+2 or 1+3 cards)
                          └─>  server2: llama-server or Strata on its own card
```

Its settings are in one file you can edit by hand: `share.conf`, beside `site.env` (see [The config
file](#the-config-file)).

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

`server add` asks the server at once and says what it found: Strata or llama.cpp, its model, its context and its
slots. `./kit share server check` asks all of them again, also when the router is stopped.

Instead of the commands you can write the same in `share.conf` (next section). The commands only change the lines
they are about, so your notes in the file stay.

The router stops when server1 restarts. Start it again with `./kit share start --background`. Its log is
`out/share/share.log`: one line per request.

## The config file

`./kit share init` writes `share.conf` beside `site.env`, with a note on every line. Edit it with any editor. A
running router reads it again within 2 seconds (`host` and `port` count at its next start). Only you can read it,
git ignores it and sync files never carry it: it holds the keys. `KIT_SHARE_CONF=/some/path` in `site.env` puts it
elsewhere.

```ini
[router]
model = hdx-fast          # the one name your team uses
host = 0.0.0.0            # 0.0.0.0: the whole network; 127.0.0.1: this machine only
port = 8100
context =                 # empty: the smallest of the servers'
kit_key = …               # the kit's own key, for ./kit share check and the page; not for teammates

[server server1]          # the kit's instance on this machine
url = http://127.0.0.1:8087

[server server2]          # the A2 box, llama-server
url = http://10.0.0.2:8084
key = the-key-it-was-started-with      # llama-server --api-key; leave the line out when it has none
# model = qwen4                        # the name to send it; left out: the name the app sent
# prefill = 400                        # tok/s, to plan with; left out: measured from its answers
# decode = 30
# off = yes                            # leave it out for now: the router sends it nothing

[teammates]               # one line each, name = key; no line: anyone on the network may use the router
alice = sk-hdxfast-…
bob = sk-hdxfast-…
```

A note starts with `#`, on its own line or after a value (with a space before the `#`). Names take letters,
digits, `.`, `_` and `-`. You can write a teammate's key yourself; `./kit share key add NAME` makes a long random
one. `./kit share config` prints the file with the keys masked.

When the file has a mistake, the router keeps running with the last version that read well. `./kit share status` and
the Share page say what is wrong and on which line, for example `in [router], port = 81oo: give a number from 1 to
65535`, or a line it does not know (`adress = …`).

The first version of `./kit share` kept its config in `out/share/share.json`. The first command after the update
writes it into `share.conf` and keeps the old file as `share.json.old`.

## A llama-server behind the name

The router talks to llama.cpp's `llama-server` the same way as to Strata. From the server it reads:

- its model and its context per request (`/v1/models`, or `/props` on older versions). llama-server divides its
  context `-c` between its slots `-np`: `-c 131072 -np 1` gives one request 128K, `-c 131072 -np 2` gives each 64K.
  The team's context is the smallest of all servers, so check this number in `./kit share server check`.
- its slots and how many are busy (`/slots`; with `--no-slots`, only how many from `/props`).
- its speeds, from the `timings` that llama-server puts at the end of each answer. Until it has answered a request
  with a long prompt, the router plans with 800 tok/s reading and 50 tok/s answering. A slow card that never gets a
  request is never measured: set `prefill` and `decode` for it in the file.

It sends the key as `Authorization: Bearer …`, which `--api-key` accepts. llama-server with one model takes any model
name, so `hdx-fast` works.

**Router mode** (llama-server started with presets or `--models-dir`, several models behind one port) is read too.
Its `/v1/models` lists every model with its status and command line. The router uses:

- the model named by `model =` in the server's section, else the one whose name (or alias) is the team's name, else
  the first one that is loaded. When the team's name is not one of its models, the router sends that model's own name.
  A `model =` that it does not have marks the server down, with the names it has.
- its context per request from `meta.n_ctx` (`--ctx-size` divided by `--parallel`). The `context_length` it lists is
  the model's trained length (1M for Qwen4), not what a request may use. For a model that is not loaded the router
  works it out from the command line and shows "about".
- its slots from `/slots?model=NAME&autoload=false`: asking never makes llama-server load a model.
- A model that is not loaded stays up, but the router plans 2 minutes for the load, so the other servers take the
  requests while they can. The first request it gets loads the model.
- llama-server starts each model as a process of its own, on a new port each time. A model that loads again, or is
  unloaded, counts as a restart: the router forgets what that server held.

llama-server does not say when it started. The router notices a restart when the server stops answering and then
answers again, and forgets what that server held. A restart quicker than 2 seconds is not seen; the next turn of each
conversation there is then read in full once.

How many conversations a llama-server keeps in its cache depends on its slots and `--cache-ram`. The router assumes
it keeps every conversation it was sent. With one slot it may keep only the last one, and a teammate's next turn is
then read in full there. The Share page's Requests table shows how much of each prompt was cached.

## The two modes

The router does not care how server1 runs its cards. Each address is one server, also when it is a router of the kit
with several engines: the router reads its engines and slots from the server itself. You switch modes on server1 only.

| Mode | On server1 | Context for the team |
|---|---|---|
| 1: 2 + 2 cards, and server2 | the instance `qwen4-2-2`: layout 2+2 of the qwen4 recipe | 128K: server2 has 128K, the 2+2 engines 256K |
| 2: 1 + 3 cards, and server2 | the instance `qwen4-1-3`: layout 1+3 | 128K: the 1+3 layout has 128K on both engines |

Make the two instances once, and name the two modes once:

```sh
./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --layout 2+2 --instance qwen4-2-2
./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --layout 1+3 --instance qwen4-1-3
./kit share mode add mode1 --instances qwen4-2-2 --about "2 + 2 cards here, and server2"
./kit share mode add mode2 --instances qwen4-1-3 --about "1 + 3 cards here, and server2"
```

On the page: the Serve page makes the instances (New config, Kind: Router, layout 2+2 or 1+3), and the **Modes**
card of the Share page names the modes (Add a mode). In `share.conf` a mode is a section:

```ini
[mode mode1]
about = 2 + 2 cards here, and server2
instances = qwen4-2-2
```

Then switch whenever you want, with the page's **Switch to** button or:

```sh
./kit share mode mode2         # switch to mode 2
./kit share mode               # the modes, and which one is on
./kit share mode mode1 --plan  # what a switch would do; changes nothing
```

A switch stops the instances of the other modes (requests running there are cut off), waits until their cards are
free, starts this mode's instances and waits until they have loaded. The router keeps running: while server1
loads, it sends all requests to server2, and afterwards it sees that server1 started again. Both layouts answer on
port 8087, so the router's servers stay the same.

Instances that are in no mode are left alone. When one of them holds the cards a mode needs (for example the 4-card
instance you serve now), the switch stops before it changes anything and names it. Stop it on the Serve page, or
switch with `--stop-others` (on the page: the button "Switch, also stopping …"). `--no-wait` returns once the
instances are started. The page's tick box "Mock engine" (`--mock`) tries a switch with Strata's mock engine: no
cards, no model.

Mode 2 also works as two instances on two ports: `--variant 3gpu --instance qwen4-3gpu` on 8087 (256K) and
`--variant 1gpu --instance qwen4-1gpu --port 8088`. Add the second one as its own server
(`./kit share server add server1b http://127.0.0.1:8088`) and give each mode its servers:

```ini
[mode mode1]
instances = qwen4-2-2
servers = server1, server2              # server1b is off in this mode

[mode mode2b]
instances = qwen4-3gpu, qwen4-1gpu
servers = server1, server1b, server2
```

`servers =` turns the router's other servers off (`off = yes`) when you switch to that mode. Without it, a switch
leaves the servers as they are.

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
- The speeds come from Strata's `/metrics` and from the `timings` in each answer (llama-server). Until a server has
  answered a few requests, the router plans with 800 tok/s reading and 50 tok/s answering. `prefill` and `decode` in
  the file (or on `server add`) set them by hand.
- The router remembers which messages it sent where (a hash of each message, about 200,000 of them). It does not see
  the servers' caches. When a server starts again, the router forgets what that server held.
- A prompt longer than a server's context does not go there. When a server answers that a prompt is too long for its
  context, the router tries a server with a larger one.
- A server that does not answer, or answers 502, 503 or 504 before anything reached the app, is skipped. The request
  goes to the next one. The router asks every server how it is every 2 seconds.
- An app that closes its connection ends the request on the server too.

**Several requests at once.** The router does not queue requests itself (unless a teammate has an `at_once` limit,
below). Each request gets its own thread, and it is sent to a server at once. A Strata instance with `parallel 3`
runs 3 at the same time, and so does a llama-server with `--parallel 3`. So server1 and server2 run 6 at the same
time. A 7th request goes to the server that will be done first, counting one more answer for a full one. It waits
there, in that server's own queue, for a free slot. The router chooses again for each request; it does not move a
request once it is sent.

## Limits per teammate

Optional. With no `[limits]` in the file, there are none. A `[limits]` section is for every teammate; a
`[limits NAME]` section is for one of them and goes over the `[limits]` one.

```ini
[limits]
at_once = 2

[limits alice]
at_once = 3
decode_per_hour = 200000
```

| Limit | What it does |
|---|---|
| `at_once` | requests of one teammate at the same time. More wait in the router for one of theirs to end, 10 minutes at most, then get 429. Others do not wait for them. |
| `max_prompt` | tokens of one prompt, as the router estimates them. A longer one is refused with "request exceeds the context window", as a server would refuse it. Their Pi config gets it as its `contextWindow`, so Pi compacts before. |
| `max_output` | tokens of one answer, the thinking included. A request that asks for more, or for no limit, is sent with this one. Their Pi config gets it as `maxTokens`. |
| `prefill_per_hour` | prompt tokens the servers read for them in the last hour. What a server had cached is not counted: the next turn of a long conversation costs only its new part. |
| `decode_per_hour` | answer tokens in the last hour. |

The two hourly limits are checked before each request. A request that starts under the limit runs to its end, so
the count can go a little over. After that, the router answers 429 with `Retry-After`: the seconds until enough of
the hour has passed. The count is the servers' own, from the usage in each answer. It is kept in `usage.json` beside
the router's log, so a restart of the router does not reset it.

```sh
./kit share limit alice --at-once 3 --decode-per-hour 200000
./kit share limit all --at-once 2          # the [limits] for everyone
./kit share limit alice --at-once 0        # 0: no limit
./kit share limit                          # the limits and each teammate's last hour
```

A running router takes them within 2 seconds. After a change of `max_prompt` or `max_output`, give the teammate a
new Pi config. The kit's own key (`./kit share check`) has no limits. On the page, the Teammates card shows each
teammate's limits, their requests now and their last hour; **Limits** sets them.

What the limits are not: a share of the servers' speed. A teammate's request runs at the speed of the server and its
other requests. A limit says how much and how many, not how fast. To keep one teammate from filling all the slots,
use `at_once`.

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
| `./kit share server add NAME URL [--key-file F \| --no-key] [--model M] [--prefill N] [--decode N]` | a server behind the name; again with the same name changes only what is given |
| `./kit share server add NAME --instance INST` | an instance of the kit on this machine: its port and its key |
| `./kit share server remove NAME` | requests running there finish |
| `./kit share server check [NAME]` | ask the servers now what they are: kind, model, context, slots |
| `./kit share config` | print `share.conf` with the keys masked |
| `./kit share mode` | the modes, and which one is on |
| `./kit share mode NAME [--plan] [--no-wait] [--stop-others] [--mock]` | switch this machine to a mode |
| `./kit share mode add NAME --instances A,B [--servers X,Y] [--about TEXT]` / `mode remove NAME` | the modes; add again with the same name changes it |
| `./kit share key add NAME` / `key remove NAME` / `key list` | the teammates' keys (`list` masks them) |
| `./kit share start [--background]` / `stop` | the router (the servers keep running when it stops) |
| `./kit share status [--json]` | the servers, their state, the last requests |
| `./kit share check [--as NAME]` | one short request through the router |
| `./kit share pi NAME [--address HOST]` | the teammate's Pi config |
| `./kit share limit [NAME\|all] [--at-once N] [--max-prompt N] [--max-output N] [--prefill-per-hour N] [--decode-per-hour N]` | limits per teammate; no NAME lists them with each one's last hour |
| `./kit share log` | the end of the router's log |

A running router takes a changed config (servers, keys) within 2 seconds, from the commands or from your editor.
Requests that are running go on.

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

- In front of a stand-in that answers as llama-server does (written from llama.cpp's source, `tools/server`, not a
  real llama-server) next to a Strata stand-in: the router read it as llama.cpp with its context, slots and model,
  four teammates at once kept their conversations on one server each, later turns on it were cached, its speeds
  were learned from its `timings`, `model =` changed the name it got, a 150K prompt went to the 256K server,
  `off = yes` sent it nothing, `--no-slots` and a restart were handled.
- Modes, with Strata's mock engine in the kit's run image (podman, no cards) and the router running: three modes on
  one port and a second one, as for 2+2, 1+3 and 3gpu + 1gpu. Each switch stopped and started the right instances
  (about 10 s each with the mock engine; the real model takes minutes to load), turned the servers on and off, and
  70 requests sent during a switch were all answered by the other server. Switching to the mode that is on did
  nothing; a mode with an instance that has no config, an unknown server or a mistake in the file was named. What
  holds the cards was checked with made-up cards only: the laptop has none. The same on the page: add modes with the
  form, switch with the mock engine, remove a mode.
- llama-server in router mode, as a stand-in written from llama.cpp's `server-models.cpp` and shaped like a real one's
  `/v1/models` (two presets, one loaded): the router read its context per request (128000, not the 1M trained length),
  its slots and how many were busy, and its other model. It sent the model's own name when the team's name differed.
  For a model that was not loaded, it worked out the context from the command line and never made it load from its
  polls. It sent new conversations to the other server meanwhile, and saw a load and an unload as restarts. A
  `model =` it does not have was shown as down with the names it has.
- Limits, against a stand-in with 3 slots: with `at_once = 2`, alice's 3rd and 4th requests reached the server when
  her first ones ended, while bob's went at once. `max_output` lowered `max_tokens` and `max_completion_tokens` and
  set one when the request had none. `max_prompt` refused a longer prompt the way a server does, and the Pi config
  took both. `decode_per_hour = 100` let 30 + 40 + 40 through and then answered 429 with Retry-After. The cached part
  of a conversation's next turn was not counted in `prefill_per_hour`. The count stayed through a restart of the
  router. The kit's own key had no limits. On the page, the Limits form wrote the file and the table showed them.
- The config file: the commands kept notes written by hand, a file with a mistake was named with its line while the
  router kept the last good one, `./kit share config` masked every key, and the old `share.json` moved into
  `share.conf`.

Not tested here: Pi itself, a real llama-server, the real servers, and long runs.
