# Bench bridge

A small program for a watch repair shop's bench computer. It runs
[Timegrapher](https://github.com/peterhudson/timegrapher)'s released command line, reads the
JSON it prints, and posts each timing reading to the shop's back office over HTTPS, with the
bench's own token. From its 1.2.0 the program is called Open Timegrapher; its command line is
still `timegrapher`, and this page calls it Timegrapher.

- It only calls out. Nothing connects to it, and it runs no command it was sent.
- It contains no Timegrapher code. Timegrapher is a separate program by another developer;
  the bridge starts it and reads its documented output.
- Python standard library only. Nothing to install with pip.
- A reading is never lost: it is written to an outbox before it is posted and removed only
  when the server says it is stored. The server stores a reading once however often it is sent.

The back office is the shop's own server and is not part of this repository. The bridge
speaks the nine calls listed under "What it sends"; a server that answers them takes its
readings.

## What it does

- **Read from Bench.** It stays running, and when staff ask for a reading in the back office
  it listens for 80 seconds and posts the reading. While it listens it sends the live view,
  so the back office can draw the watch's paper strip a second or two behind the watch.
- **A reading by hand.** `bench-bridge read` takes one reading of a watch you name at the
  bench.
- **The lift angle.** It hands Timegrapher the movement's lift angle the back office holds
  for the watch, so the amplitude is computed with it.
- **Power Reserve Tests.** Started in the back office, a test records until the watch stops,
  up to 80 hours, and the bridge posts how long the watch ran and a table of each hour. With
  Timegrapher 1.1.0 or later a test can be stopped early and keeps the hours so far.

Update the bridge BEFORE Timegrapher: it is written to read the Timegrapher it knows and the
one after it.

## What the bench computer needs

- Windows 10 or 11.
- Open Timegrapher 1.2.0 (Timegrapher 1.1.0 still works, and 1.0.1 without stopping a test
  early), unzipped. Its **Command Line** folder holds `timegrapher.exe`. A bench set up with
  an older Timegrapher moves to a newer one with `bench-bridge timegrapher "<full path to the
  new timegrapher.exe>"`, keeping its token (see "Moving to Open Timegrapher 1.2" below).
- Python 3.11 or newer (3.13 recommended), from python.org.
- This folder, anywhere you keep it, such as `Documents\bench-bridge`.

## Set it up

1. In the back office, an admin adds this bench. The back office shows the bench's **token**
   once and the **address for the bridge**.
2. On the bench computer, in this folder:

   ```
   bench-bridge setup
   ```

   It asks for the address and the token (the token does not show as you paste it), checks
   both with the server, finds Timegrapher and asks which microphone is on the watch stand.
3. Measure the microphone's clock once. It takes 20 minutes, with nothing on the microphone,
   and this computer's own clock must be set from the internet:

   ```
   bench-bridge clock
   ```

   Timegrapher keeps that correction per Windows user, so always run the bridge under the
   sign-in that measured it. Without it, the rate carries the sound card's clock error and the
   reading says the rate was not corrected.
4. Prove the chain with no microphone:

   ```
   bench-bridge selftest
   ```

A lost token cannot be shown again: in the back office, click New token beside the bench
and run setup with the new one. The bench keeps its stations, its settings and any test it
is running. Revoke is for a computer retired for good: adding it again makes a new bench.

## Update it

The bench's settings and its token are kept in this Windows user's own folders (the table
under "What it keeps on this computer"), not beside the program, so an update is only new
program files. Nothing is set up again and no new token is needed.

1. Close the bridge's window. A Power Reserve Test that is recording carries on: its recorder
   is its own program, and the bridge finds it again when it starts. While the bridge is
   closed nothing is reported, though: the shop sees no new figures, a stop asked for is not
   acted on, and the computer is no longer asked to stay awake. With a test running, start
   the bridge again straight away (step 3) and do not wait for the next sign-in.
2. Put the new files **over the old ones, in the same folder**. If the bridge starts at
   sign-in (`autostart on`), the one Startup file holds the full path of the folder it was
   turned on from: unpacked into a new folder, the old bridge still starts at the next
   sign-in and holds the lock, and the new one is refused as a second bridge. If you do want
   a new folder, run `bench-bridge autostart on` again from it, which rewrites that file.
3. Start it: `bench-bridge run`, or the Startup file at the next sign-in. `bench-bridge
   --version` says the version of the files in this folder on its first line, with the
   licence notice under it; the bridge that is running says its own version in the first
   line of its window.

A newer Timegrapher is its own step: `bench-bridge timegrapher "<full path to the new
timegrapher.exe>"`, then start the bridge again.

## Moving to Open Timegrapher 1.2

Update the bridge first, then:

1. Unzip Open Timegrapher 1.2.0 for Windows. It unpacks into a folder of its own, `Open
   Timegrapher 1.2.0`, and its **Command Line** folder holds `timegrapher.exe` as before.
2. Point the bench at it, which checks the program by asking its version and keeps the token:

   ```
   bench-bridge timegrapher "C:\...\Open Timegrapher 1.2.0\Command Line\timegrapher.exe"
   ```

3. Close the bridge's window and start it again. A Power Reserve Test already recording
   carries on with the Timegrapher it started with; the next one uses 1.2.

What 1.2 changes at the bench:

- **No figures where no watch was heard.** Noise, hiss or an empty stand no longer gives a
  beat rate, beats or an amplitude. A check of an empty stand reads "no regular beat heard"
  and now goes with no beat rate at all (1.1 named a rate it guessed from the noise).
- **Figures can go blank for a moment.** 1.2 gives no figures on only a second or two of
  beats, as after a knock or a dropout, and none while no watch is heard. The running figures
  of a check, and the latest reading of a Power Reserve Test, then show none, and the test's
  trend has a gap there. Nothing is filled in, and the check or the test goes on.
- **A watch read at a rate it does not beat at gives no rate.** A Power Reserve Test holds
  the beat rate its first 45 seconds found. If that read found the wrong rate (a knock or a
  loud voice during it), 1.2 reads no rate at the rate held, and mostly no figures at all,
  from the test's start, and its hours have none; the bridge sends the rate Timegrapher hears
  instead (`bph_heard`), so the back office can say what the watch beats at. Such a test
  measures nothing: abandon it and start it again with the bench quiet. Before 1.2 such a
  test could show a rate that meant nothing.
- **A new ending.** A stop the recorder's live check found that the saved sound does not
  show now ends a test as `stop_not_confirmed`: the watch still ran, and its run time is at
  least that. The bridge has known it since 0.9.1, and the console says it in words.

## Read from Bench

Leave the bridge running on the bench computer:

```
bench-bridge run
```

It asks the shop's server for work every couple of seconds; the server never calls it. When
staff ask for a reading of a watch in the back office, the bridge picks the request up, says
which watch it is for, listens for 80 seconds and posts the reading. Put the watch on the
stand, dial up, before asking, and keep the bench quiet while it listens.

- **Start it at sign-in:** `bench-bridge autostart on` puts one small file in this Windows
  user's own Startup folder, which opens the bridge in a minimized window each time that user
  signs in. `bench-bridge autostart off` removes it. No service, nothing installed, no
  administrator rights.
- **Stop it:** close its window, or press Ctrl+C in it.
- **One bridge at a time.** A second `run` refuses to start, and `read` and `clock` refuse
  while `run` is running, as does setup's offer to measure the clock: two recorders on one
  microphone would spoil both takes.
- **The live view:** while it listens, the bridge has Timegrapher keep its live file in the
  take's folder and sends what it holds with each "still listening" call, about once a
  second: the beats of the last 30 seconds (when each came, and how early or late against a
  clock at the beat rate) and the running rate, amplitude and beat error. Numbers only. They
  are a view on the microphone's own clock; the reading that is stored still comes from
  Timegrapher's report after the take. Sound never leaves this computer. A running figure
  outside what the server keeps (an amplitude past 400 degrees, read with too high a lift
  angle, say) is left out, never moved to the bound, here and in a Power Reserve Test's
  summary: the server drops a whole view or summary that holds one.
- **Cancel:** when staff cancel a request the bridge stops listening within a couple of
  seconds and nothing is stored.
- **A microphone that is not there** (0.9.7): when Timegrapher stops with an error and its list
  of microphones no longer holds the stand's, an empty list included, the server is told
  `microphone_missing` rather than `timegrapher_failed`, and the console names the stand and
  says to check that its microphone is plugged in, in the USB port it was set up on. A USB microphone in another port can be a
  new microphone to Windows, with a new id: put it back, or set the stand on it again
  (`bench-bridge stations set`). A stand on the default input is missing only when Timegrapher
  lists no input at all, and when the list cannot be had nobody can tell, so the failure stays
  `timegrapher_failed`. Only an error asks: a take that runs out of time stays `timed_out`, and
  a recording played in place of the microphone (`--file`) never asks.
- **If the server cannot be reached** the bridge says so once and keeps trying. A reading
  taken meanwhile is kept and sent by itself when the server answers again. The same holds
  for a redirect, and for a 404 page that is not the server's own (its host's, while the
  server is down or being restored): neither says anything about the reading.
- **If the bench's token is revoked** the bridge says so, asks again for about ten minutes
  (a server whose database is being restored refuses the token for a moment too), and then
  stops; refused when `run` starts, it stops at once. If the bench is still listed in the
  back office its token was replaced: run setup with its New token. If it was revoked, add
  it again there and run setup.

A request tells the bridge which watch the reading is for and nothing else that matters: the
position and the length are this bench's own settings, and the bridge checks every request
against its own list of positions and its own bounds (20 to 120 seconds) before it starts
Timegrapher. Nothing else in a request reaches Timegrapher's command line.

## Power Reserve Tests

With the bridge running, staff start a Power Reserve Test in the back office for one of this
bench's stations. The bridge picks it up and starts Timegrapher's recorder in power reserve
mode, which records until the watch stops (the last beat before 10 minutes with none) or 80
hours pass.

- **The first 45 seconds.** A test starts with one ordinary 45 second take on Auto, in a
  folder of its own beside the run (`NAME.bridge\first-read`), and the recorder starts when
  it ends, with `--bph` at the beat rate that take found: Timegrapher then holds that rate for
  the whole run. On Auto, noise at the bench, such as loud voices, could make the recorder
  lock another rate and end the test "stopped" while the watch still ran (Timegrapher issue
  #2496). A rate held wrong would spoil the whole run, so a first read that heard no regular
  beat, or heard only 72,000 bph (what a timing microphone's own 1 kHz line reads as with no
  watch on the stand, Timegrapher #2112), records nothing: the test fails as `no_rate`. While
  the first read listens its latest figures are sent. The run time counts from the recorder's
  first beat, about a minute after the start. Keep the bench quiet in those first 45 seconds:
  with Open Timegrapher 1.2 a test held at a rate the watch does not beat at shows no figures
  at all, and is started again (see "Moving to Open Timegrapher 1.2").
- **A station** is one stand and its microphone. `setup` names the stand on the bench's
  microphone ("Stand 1" by default) and the position it holds the watch in. The bridge reports
  its stations to the server when it starts; which microphone a station is never leaves this
  computer. If the server cannot take them then (no answer, a moment's trouble), they are sent
  again every minute and the tests come on once it does. Whatever becomes of the report, the
  tests already recording on this computer are watched: their figures, Stop and Abandon, and
  their results. More stands are added with `bench-bridge stations` (below).
- **Several at once.** The bridge can run one recorder a station, side by side, and tells the
  server so. The server decides: it hands a bench one job at a time until the shop allows
  more than one on that bench (starting a recorder asks every input what it supports, which
  can disturb a recording in progress, so try it with your microphones first). Read from
  Bench always listens on the first station's microphone.
- **The bench stays online.** The recorder is its own process, so `run` goes on asking for
  work. At the pace the server sets (`summary_every_s` in its hello; 30 seconds when it sets
  none) it sends the run's latest reading and the trend of the run so far (numbers only,
  never sound), and when the recorder ends it posts Timegrapher's power-reserve document: how
  long the watch ran, how the run ended, each hour's rate, amplitude and beat error, and the
  beat rate the run was read at.
- **The run's own trend.** Timegrapher's live file keeps about a reading a second, but not
  evenly over a long run, so the bridge keeps the run's own trend beside it (`trend.json` in
  the run's `.bridge` folder), folded from the live file every half second by a thread of its
  own: a little over the last hour (65 minutes) as one point every 15 seconds and the whole
  run as one point every 15 minutes. A point is the median of the readings Timegrapher gave
  in that stretch, and needs enough of them (five readings for a quarter minute's figure, a
  third of its quarter minutes for a quarter hour's). A quarter minute's beat error is the
  median of its readings from the unlock when it has five of them, and from the drop only
  when it has not, never one median over both. A stretch with too few readings leaves no
  point, and nothing is filled in. The trend is kept on disk, so it carries on when the
  bridge is stopped and started again. It is sent only to a server that says it draws it
  (`run_trend`, in its hello and in its answer to every summary); any other is sent
  Timegrapher's own list. `bridge.log` says once when a run's own trend is not sent.
- **A result the server keeps.** A figure outside what the server keeps (an hour's rate past
  9,999 s/d, say) is left out of the result, never moved to the bound, and `bridge.log` says
  how many; `record.json` keeps them. A result refused all the same is reported as
  `result_refused`, and the console says where the recording is. The server keeps nothing of
  that test, so its two folders are kept until you delete them, whatever `keep_run_days`
  says, and `bench-bridge status` lists them. Once the cause is put right (an update of the
  bridge, or of the server), `bench-bridge resend` sends the result again, read afresh from
  what the recorder printed. A server that takes it keeps the test, and its folders then go
  `keep_run_days` after that, as for any posted result; refused again, it stays kept and the
  console says why. `run` never sends such a result again by itself.
- **A file held for a moment.** A run's files are read and replaced on every round, and
  another program (a virus scanner, a backup) can hold one for an instant. That is that
  round's trouble only: a state that could not be kept is kept on a later round, a finished
  run's result that could not be read is read again for up to ten minutes before it is given
  up, and the log says so once.
- **It survives a restart.** The recorder keeps going if the bridge is closed, and the next
  `run` finds it from its state file and posts its result. The same holds when the server
  cannot be reached: the result is kept and sent when it answers.
- **No test is left open by a lost answer.** A failure the server could not be told of at
  once is kept in `unsent_fails.json` as well as in memory, so a restart loses none. At its
  start, and after every time the server could not be reached, the bridge asks which tests
  the server has open on this bench, and fails (`no_record`) any this computer has no record
  of and was never handed: one the server would otherwise keep running while the bench took
  no other job. A test with a state file here is never failed that way, and neither is one
  this computer was handed (`handed.json`: one with no state file is said in the window and
  left for a person). A runs folder it cannot see or list is "cannot tell", and it asks
  again later.
- **Stopping a test early.** With Timegrapher 1.1.0 or later the bridge starts each run's
  recorder with its own stop file (`record --stop-file`) and says in every summary that the
  run can be stopped. When staff stop the test the server says so in the answer to the next
  summary, the bridge makes the file, and Timegrapher ends the recording "by hand", reads the
  hours so far and the bridge posts that result as for any other ending. The bridge reads
  `timegrapher record --help` once to know whether its Timegrapher can; with 1.0.1 a run
  still ends by itself. Since 0.9.8 the bridge makes the file only once the recorder records
  (its live file is there): Timegrapher refuses a stop file that is already there when it
  starts, so one made just after the recorder was started, on a busy computer, ended the test
  with no result. A stop asked before then waits for a later summary.
- **Abandoning a test** in the back office ends a run with no result; the bridge ends the
  recorder at its next word and the sound stays on this computer.
- **Keep the computer awake and on.** While a recorder runs the bridge asks Windows not to
  sleep. It cannot stop a forced restart, so set Windows' active hours, or pause updates,
  while a run goes.
- **Room for the sound.** An 80 hour run writes up to 27.6 GB of sound (0.35 GB an hour). The
  bridge refuses a run with less than 30 GB free where runs are kept,
  `%LOCALAPPDATA%\bench-bridge\runs` unless `setup --runs-dir` names another drive (kept as a
  full path; setup refuses to move the runs while a test records); with another run recording
  it also keeps the room that run may still write. A run's sound is deleted 14 days after its
  result was posted (`keep_run_days`); the result stays with the server. A run whose result
  the server refused is kept until you delete it.
- **Why a run did not happen**, as the bridge tells the server: `disk_full` (too little
  room), `no_station` (this computer has no such station), `microphone_missing` (0.9.7: the
  first read stopped with an error and Timegrapher no longer lists the station's microphone),
  `recorder_ended` (the recorder ended with no result), `bad_request` (a value outside the
  bridge's own bounds).

### Stations: `bench-bridge stations`

```
bench-bridge stations                                   # list them, and the microphones Timegrapher sees
bench-bridge stations add "Stand 2"                     # by hand: it listens when you say, then asks which
bench-bridge stations add "Stand 2" --device <id> --position CU
bench-bridge stations set stand-1                       # by hand: put Stand 1 on the microphone you pick
bench-bridge stations set "Stand 2" --device <id> --position CL
bench-bridge stations check                             # what each stand's microphone hears, now
bench-bridge stations remove stand-2                    # by its key or its name, as set takes it
```

Each stand needs its own microphone (two stands on one microphone would hear one watch, so the
bridge refuses it). Run by hand without `--device`, `add` and `set` list every microphone no
other stand has, wait for you to put the watch on the stand being set up (and none on the
others) and press Enter, then listen to them all for 20 seconds at once and list what each
hears ("a watch, 28,800 bph, 290 degrees" or "no watch"), so two microphones of one make, which
Windows names alike, are told apart by where the watch is. Type the number of the one that hears
the watch, or press Enter to listen again. `check` listens to every stand's microphone the same
way, at once, for a look before a test. Listening needs the microphones, so close the running
bridge first; each short take is deleted after.

Close Timegrapher's own app (Open Timegrapher, from 1.2.0) while tests run, or any other
program that listens to a stand's microphone: a recording that starts on a microphone another
program is already listening to begins with "the computer fell behind reading this input" and
a break at its very start.

The first station is where Read from Bench listens; `set` can move it to another microphone
(which is then the bench's own, for Read from Bench and `clock` too), `setup` moves it with the
bench's own microphone, and it is never removed.
A station with a run going is neither changed nor removed. A station left on "the default
input" follows Windows' choice of default, which can change when a microphone is plugged in, so
`run` checks again when it starts: while two stations are on one microphone it leaves the tests
off and says how to fix it (Read from Bench still works), and it says when a station's
microphone is not connected. A test already recording on this computer is still watched
meanwhile; one whose first read has ended starts recording only once each stand has its own
microphone and the bridge is started again, since a stand on "the default input" could record
another stand's watch. Start the bridge again after a change, so the server sees it.

## Take a reading by hand

Put the watch on the stand, dial up, and name its work order:

```
bench-bridge read 1234
```

If the order has more than one watch the bridge lists them and asks which is on the stand,
or you can say it: `bench-bridge read 1234 2`. It listens for 80 seconds, then posts the
reading, which the back office then shows for that watch.

Why 80 seconds: Timegrapher skips the first 20 while the watch settles, and gives the rate a
plus-or-minus only after 30 seconds of reading. A 40 second check would read 20 seconds and
leave the rate with none. 50 seconds is the least that gives one.

| Command | What it does |
|---|---|
| `bench-bridge setup` | Connect this computer to the shop's server |
| `bench-bridge run` | Stay running, take the readings staff ask for and run the Power Reserve Tests they start |
| `bench-bridge autostart on\|off\|status` | Start `run` when this Windows user signs in |
| `bench-bridge read ORDER [WATCH]` | One reading of one watch, posted. `--seconds N` (20 to 120) and `--position DU\|DD\|CU\|CD\|CL\|CR` change one check; `--lift DEG` (10 to 90) gives the lift angle, which otherwise comes from the server's record of the watch, or is Timegrapher's 52 when it has none |
| `bench-bridge resend` | Post any reading the server has not accepted yet, and send again the result of a Power Reserve Test the server refused, once the cause is put right |
| `bench-bridge selftest` | A synthetic recording through the whole chain. Posts nothing |
| `bench-bridge clock` | Measure the microphone's clock (20 minutes, once) |
| `bench-bridge stations [list\|add\|set\|check\|remove]` | This bench's stands and their microphones (see Stations above) |
| `bench-bridge status` | What this bench is set up for. `--check` also asks the server |
| `bench-bridge timegrapher [PATH]` | Which Timegrapher this bench runs, and whether it can stop a Power Reserve Test early. With the full path to another `timegrapher.exe`, it checks that program and uses it from now on; the token and everything else are kept. Restart the bridge afterwards |
| `bench-bridge --version` | The version, the copyright line and the licence notice |

Exit codes: 0 done; 1 failed; 2 something to choose or a wrong argument; 3 the reading was
taken and is kept, and the server has not accepted it yet (run `bench-bridge resend`).

`run` and `read` also take `--file RECORDING`, which reads a recording in place of the
microphone, and with it `--real-time`, which plays the recording back at its real speed.
Both are for trying the chain out with no microphone.

## What it keeps on this computer

| Where | What |
|---|---|
| `%APPDATA%\bench-bridge\settings.json` | The server's address, this bench's name, where Timegrapher is, the microphone, the check's length and position |
| `%APPDATA%\bench-bridge\token.bin` | The token, encrypted with Windows' own per-user protection. A copy of the file is useless to another user or computer |
| `%APPDATA%\bench-bridge\handed.json` | The Power Reserve Tests the server handed to this computer in the last 30 days, written the moment a claim's answer is read: the bridge never fails one of these itself |
| `%APPDATA%\bench-bridge\runs_folders.json` | The folders this computer has kept runs in, so one it cannot see for a moment (a drive unplugged, a share offline) is "cannot tell", never "no tests here" |
| `%LOCALAPPDATA%\bench-bridge\takes\` | Each take, with its sound, for 30 days. Sound never leaves this computer |
| `%LOCALAPPDATA%\bench-bridge\runs\` (or `--runs-dir`) | Each Power Reserve run: Timegrapher's own folder with its sound, and beside it `NAME.bridge\` with the state file, what the recorder printed, its live file and the first read's own folder `first-read`. Deleted 14 days after the result is posted; one whose result the server refused, only by you, or 14 days after `bench-bridge resend` gets its result taken |
| `%LOCALAPPDATA%\bench-bridge\outbox\` | Readings not yet accepted by the server |
| `%LOCALAPPDATA%\bench-bridge\refused\` | A reading the server will never accept, kept for a look |
| `%LOCALAPPDATA%\bench-bridge\install_id` | This install's own id, sent with every call of `run`, so the server names as this computer's only the tests it took |
| `%LOCALAPPDATA%\bench-bridge\unsent_fails.json` | A Power Reserve run's failure the server has not been told of yet (a start that failed, a recorder that ended with no result), sent on every round until it is, also after a restart |
| `%LOCALAPPDATA%\bench-bridge\bridge.log` | What the bridge did. Never the token |
| `%LOCALAPPDATA%\bench-bridge\bridge.lock` | The lock that keeps one bridge at a time. Windows lets go of it when the bridge ends, however it ends |
| `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\bench-bridge.cmd` | Only after `autostart on`: the one line that starts `run` at sign-in |

The token is never printed, never logged and never written into the settings file.

## What it sends

Nine calls, all started by the bridge, all with `Authorization: Bearer <token>`:

| Call | What for |
|---|---|
| `GET /api/v1/bench/hello` | Is the token accepted, and which bench and shop is this; and, asked again after the server could not be reached, which Power Reserve Tests the server has open on this bench, so one this computer has no record of is failed |
| `GET /api/v1/bench/orders/{number}/watches` | The watches on one open order: number, brand, model, movement, and the lift angle the server holds for the watch (or none) |
| `POST /api/v1/bench/readings` | One reading: rate, amplitude and beat error with each plus-or-minus Timegrapher gave, the position, the length, the beat rate, the lift angle and whether it was the default, whether the rate was corrected for the microphone's clock, Timegrapher's conditions and its version |
| `POST /api/v1/bench/requests/claim` | `run` only, every couple of seconds: is there a reading to take? It says this bench's position and length; the answer is nothing, or one request, with the lift angle to use (or none). Only a position, a number of seconds and a lift angle inside Timegrapher's range ever reach its command line; anything else is refused as a bad request |
| `POST /api/v1/bench/requests/{id}/progress` | `run` only, about once a second while Timegrapher listens: still listening, with the live view (up to 400 beats of three numbers each, and up to eleven running figures, among them the beat rate heard as Timegrapher gives it: `bph_measured`, which it works out from the rate, and `bph_heard`, the rate it names where it is not the one listened at; only to a server that says it takes it). The answer says when staff cancelled |
| `POST /api/v1/bench/requests/{id}/fail` | `run` only: the reading could not be taken, or a Power Reserve run could not start or ended with no result, with one short code from a fixed list (never Timegrapher's own words) |
| `POST /api/v1/bench/stations` | `run` only, when it starts, to a server that takes Power Reserve Tests: this bench's stations, each a key, a name and a position, and that it can run several recorders at once; sent again every minute while the server could not take them. Every claim then says it runs tests |
| `POST /api/v1/bench/runs/{id}/summary` | `run` only, at the server's pace (`summary_every_s` in the hello) while a recorder runs: the latest reading (with the beat rate heard, `bph_measured` and `bph_heard`, as on the live view: `bph_heard` says the rate held is not the watch's) and the trend: to a server that draws it, the run's own, the last 65 minutes (up to 260 points of four numbers, one a quarter minute) and the whole run (up to 330, one a quarter hour) with the seconds a point of each stands for; to any other, Timegrapher's own list (up to 300 points); and whether the run can be stopped early. The answer says when staff abandoned the run, or stopped it by hand |
| `POST /api/v1/bench/runs/{id}/result` | `run`, when a recorder ends: Timegrapher's power-reserve document, with the lift angle it used, its version and the beat rate; and `resend`, for a result the server refused. Safe to send again |

Before each session it also reads the server's public `GET /api/health`, without the token,
and refuses a server that is not the copy this bench was set up for. A figure Timegrapher did
not give (no regular beat; no plus-or-minus on a short reading; from 1.2, no beat rate where
no watch was heard, and figures gone blank for a moment mid-run) is not sent, or goes as null
in a trend or an hour, and nothing is ever filled in or carried over from an earlier reading.
A server that does not know a field drops it. It never sends sound.

## Tests

```
python -m unittest discover -s tests
```

The tests use a stand-in for Timegrapher (`tests/fake_timegrapher.py`, which prints documents
written from Timegrapher's published contract, in the shapes of 1.0.1, 1.1.0 or 1.2.0 as
`FAKE_TG_VERSION` says) and a stand-in for the server. When the real
Timegrapher is on the computer (`TIMEGRAPHER_EXE`, or `timegrapher` on the PATH),
`tests/test_real_timegrapher.py` also runs it on a synthetic recording, so a change in what
Timegrapher prints shows up as a red test; one of its tests plays an 80 second recording at
its real speed and stops it, as a cancelled check is stopped, and another reads the live file
of a real take as it grows; another plays a 40 second recording back as a Power Reserve run and
reads its result; with Timegrapher 1.1.0 or later another stops a played-back run through its
stop file and reads its by-hand result; one reads an empty stand (quiet hiss the test writes),
which no first read may take a rate from; one plays a 21,600 bph recording held at 28,800,
which from 1.2.0 reads no rate and names the rate heard; and one asks for a take on a microphone
that is not there, which must say it is missing (it opens no microphone). `tests/test_run.py` holds `run`,
`tests/test_live.py` the live view, `tests/test_power_reserve.py` the Power Reserve Tests and
`tests/test_stand_in.py` the stand-in's own promises to the other tests.

## Licence

Copyright (C) 2026 Sitrell Tech LLC

This program is free software: you can redistribute it and/or modify it under the terms of
the GNU General Public License as published by the Free Software Foundation, either version
3 of the License, or (at your option) any later version.

This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY;
without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
See the GNU General Public License for more details.

You should have received a copy of the GNU General Public License along with this program,
in the file `LICENSE`. If not, see <https://www.gnu.org/licenses/>.

`bench-bridge --version` prints the short form of this notice.

The bridge holds no Timegrapher code. Timegrapher is a separate program by its own author,
under its own licence; the bridge starts it as a separate program and reads the output it
documents.
