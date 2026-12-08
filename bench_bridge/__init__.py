# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Sitrell Tech LLC

"""The bench bridge.

A small program for a watch repair shop's bench computer. It runs Timegrapher's
released command line, reads the JSON it prints, and posts each timing reading
to the shop's back office over HTTPS with the bench's own token.

It only ever calls out. Nothing connects to it, and it runs no command it was
sent: a request names a type and a few checked values (a position, a length),
never a command line. It asks the server for work every couple of seconds, and
the server never calls it.

What it does:

  * `read` takes one reading of one watch at the bench and posts it.
  * `run` stays running and takes the readings staff ask for in the back office
    (Read from Bench). While it listens it sends the live view: the paper
    strip's beats and the running figures, about once a second, as numbers only.
  * `run` also runs the Power Reserve Tests staff start in the back office: one
    Timegrapher recorder per run, detached, watched until the watch stops, with
    a summary at the back office's pace and the hour table at the end. A run
    survives the bridge being stopped and started again (runs.py). A test starts
    with a 45 second read on Auto, and the recorder then holds the beat rate
    that read found (`record --bph`) for the whole run: on Auto, noise at the
    bench could make the recorder lock another rate and end the test while the
    watch ran (Timegrapher issue #2496). With Timegrapher 1.1.0 a test can be
    stopped early through Timegrapher's own stop file, keeping the hours so far;
    the file is made only once the recorder records (0.9.8), as Timegrapher
    refuses one that is already there when it starts.
  * It keeps each run's own trend (trend.py): the last hour as one point a
    quarter minute and the whole run as one a quarter hour, each the median of
    Timegrapher's readings, folded from the live file every half second. It is
    sent to a server whose hello says it draws it (`run_trend`); any other is
    sent Timegrapher's own list.
  * It can run several recorders at once, one a station (a stand and its
    microphone), when the shop allows more than one job at a time on the bench.
    `bench-bridge stations` lists, adds, sets, checks and removes the stations.
  * Nothing is lost to a moment's trouble. A reading waits in an outbox until
    the server has it. A failure the server was not told of is kept in a file
    and sent again. A file another program holds for an instant is read again
    on a later round. The bridge asks the server which tests it has open on
    this bench, and fails any this computer has no record of and was never
    handed. And the tests recording here are watched whatever became of the
    stations report when `run` started; stations the server could not take
    then are sent again until it does.
  * A take whose microphone is not there (Timegrapher stopped with an error and
    no longer lists it) is reported as `microphone_missing`, and the console says
    to check that it is plugged in, in the USB port it was set up on.
  * A result's figures the server would not keep are left out, never moved to a
    bound, and a result refused all the same is reported as such, and kept on
    this computer until a person deletes it; `bench-bridge resend` sends it
    again once the cause is put right. The running figures of the live view
    and of a test's summary are held to the same bounds.

It contains no Timegrapher code. Timegrapher is a separate program by another
developer; the bridge starts it and reads its documented output.

Standard library only. No third-party package is imported anywhere.

The bridge is free software under the GNU General Public License, version 3 or
later. `bench-bridge --version` prints the copyright line and the licence's
short notice under the version.
"""

__version__ = "0.9.8"

# What `bench-bridge --version` prints under the version (0.9.2): the copyright line and
# the short notice the GNU General Public License suggests for a program run in a
# terminal. The licence itself is the file LICENSE beside the program.
COPYRIGHT = "Copyright (C) 2026 Sitrell Tech LLC"
LICENCE_NOTICE = (
    COPYRIGHT + "\n"
    "This program comes with ABSOLUTELY NO WARRANTY. It is free software, and you are\n"
    "welcome to redistribute it under the terms of the GNU General Public License,\n"
    "version 3 or (at your option) any later version. See the file LICENSE."
)

# The bridge <-> server contract this build speaks. The server's hello names
# the contract it speaks and the oldest bridge it accepts.
CONTRACT = 1
