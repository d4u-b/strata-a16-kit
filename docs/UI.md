# The kit as a web page

For when you do not want a terminal. One command starts the page; after that everything is buttons.

```sh
./kit ui --background        # start it, detached. It prints the address, which ends in ?key=...
./kit ui --url               # print the address again
./kit ui --stop              # stop it
./kit ui                     # or run it in the terminal until Ctrl-C
```

The page needs nothing but Python's own library (3.6 or newer), so it runs on the server as it is. It loads no
font, script or picture from anywhere else.

## Opening it

On the laptop, open the printed address in the browser.

On the server the page answers on `127.0.0.1` only. To reach it from your own computer:

- **A tunnel (the safe way):** `ssh -L 8770:127.0.0.1:8770 <server>`, then open `http://127.0.0.1:8770/?key=...`
  on your computer.
- **On the network:** `./kit ui --background --host <the server's address>`. Then whoever has the address with the
  key can run the kit's commands as you, and the key travels unhidden (plain http). Use this only on a network you
  trust.

Other settings: `--port N` (default 8770; `KIT_UI_PORT` and `KIT_UI_HOST` in `site.env` do the same), `--new-key`
(old addresses stop working). The key is kept in `out/ui/key`, readable by you only. After the first visit the
browser remembers it, and the address bar no longer shows it.

## What is on it

| Section | What you can do |
|---|---|
| Overview | See the machine, the release, the images, the cards' memory, what runs. Check the machine (`./kit doctor`). |
| Serve | Start, stop, plan, read the logs of and delete an instance. Give one instance another release from now on (Start options). "CPU cores": whole cores of its own, on the NUMA node of its cards, for two instances on one machine; empty for every CPU. The line of a running instance names its CPUs. Write a new config from a recipe: one engine, or a router of several engines behind one port. Give the configs that exist the recipe's present switches. |
| Tune | See and change the engine settings of an instance, test its speed, try other settings without touching the config, compare the results, see the speed of your programs' last requests ([TUNE.md](TUNE.md)). |
| Share | One model name for your team in front of several servers: the modes of this machine (which instances run; one button switches), the servers and their state, the teammates' keys, limits and Pi config, the last requests and which server took them ([SHARE.md](SHARE.md)). |
| Models | Check a recipe's files, see the steps, prepare. |
| Build | Apply the patches, move to a new Strata release, build or load the images, compile the engines, see the releases and which instances run on each; move every instance to a release. |
| Sync | Make a sync file and download it; upload a file from the other machine and apply it. |
| Measure | Start a round (also the same arms on two releases side by side, with the instances paused), see the arms, read the results. |
| Tasks | Every command the page ran, with its output. |

**The page has no commands of its own.** Every button runs one `./kit` command. The panel at the bottom shows that
command and what it printed, so you always see what was done, and you can run the same line in a terminal.
The page offers only the kit's commands; it cannot run anything else.

## Carrying a sync with the browser

If your computer can open both pages, the browser can carry the file:

1. On the laptop's page: Sync, Make the file, then Download.
2. On the server's page: Sync, choose that file, Upload, then Apply.

The way back is the same: Make the answer file on the server's page, download it, upload it on the laptop's page.

## Things to know

- **Stopping a task** (the button in the output panel) ends that command and the containers it started for itself,
  as Ctrl-C in a terminal would. It does not touch an instance that serves. Stopping the page stops its running
  tasks the same way; what the kit serves on the cards keeps running.
- **One thing at a time, where it matters.** Two builds, two rounds, two syncs or two starts of the same instance
  do not run together: the page says which task is in the way. Looking (plan, logs, check, status) always works.
- **Stop always works.** An instance can be stopped while its start still waits for the model.
- **Cards.** "Automatic" takes free cards at each start; or choose them by number. The list says which cards are free and
  which instance has the others. The Overview shows the same beside each card's memory.
- **Context and requests at once** can be set for a new config and for one that exists. The page says how much card
  memory the conversations then take. A change counts from the next start: stop the instance, choose, start.
- **Deleting an instance** removes its config, its logs, its measured profiles, and the chat settings and pictures
  Strata's server kept beside the config. Then the name is free for a new config. An instance that runs is not
  deleted: stop it first. The model, its prepared files, the releases and the results of rounds stay. In a terminal:
  `./kit serve delete <instance>`, with `--dry-run` to see the list first.
- **After a sync that changes the kit,** start the page again: `./kit ui --stop && ./kit ui --background`. The
  address stays the same.
- **The tasks' output** is kept in `out/ui/tasks`, the last 200 of them.
- **The page asks before** it stops or deletes an instance, applies a sync, prepares a model or starts a round.
- **What it cannot do:** edit `site.env` or the parts of a config that Tune does not show (use an editor), and anything the kit has no command for.
