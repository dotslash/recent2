[![Build Status](https://travis-ci.com/dotslash/recent2.svg?branch=master)](https://travis-ci.com/dotslash/recent2)
[![codecov](https://codecov.io/gh/dotslash/recent2/branch/master/graph/badge.svg)](https://codecov.io/gh/dotslash/recent2)
[![PyPI version](https://badge.fury.io/py/recent2.svg)](https://badge.fury.io/py/recent2)
# Recent

Recent is a more structured way to log your bash history.

The standard `~/.bash_history` file is inadequate in many ways, its
worst fault is to by default log only 500 history entries, with no timestamp.
You can alter your bash `HISTFILESIZE` and `HISTTIMEFORMAT` variables but it
is still a unstructured format with limited querying ability.

Recent does the following.

1. Logs current localtime, command text, current pid, command return value,
   working directory to an sqlite database in `~/.recent.db`.
2. Logs history immediately, rather than at the close of the session.
3. Provides a command called `recent` for searching bash history.

## NOTE about [trengrj/recent](https://github.com/trengrj/recent)

`recent2` started off as a fork of [trengrj/recent](https://github.com/trengrj/recent).
I used [trengrj](https://github.com/trengrj)'s util for about a month and I really
liked it. However I saw some short comings in the tool. I made a clone because the original
project seems to be unmaintained.

Most of the core logic is written by [trengrj](https://github.com/trengrj). I added
a lot of incremental patches for the things that interested me. I intend to actively
maintain this as I see more interesting use cases.

## Installation instructions

Install the recent2 pip package via pip (python 3)

`pip3 install recent2`

Add the following to your `.bashrc` or `.bash_profile`.

`export PROMPT_COMMAND='log-recent -r $? -c "$(HISTTIMEFORMAT= history 1)" -p $$'`

And start a new shell.

## Usage

See example usage at https://asciinema.org/a/271533

### Help Text

```sh
> recent -h
usage: recent [-h] [-n 20] [-C N] [--status_num 0] [--successes_only]
              [--failures_only] [-w /folder] [--cur_session_only]
              [-d 2016-10-01] [--return_self] [--char_limit 200]
              [--env key[:val]] [--hide_time] [--debug] [--detail]
              [--columns COLUMNS] [-re] [-sql] [--nocase]
              [pattern]

recent is a convenient way to query bash history. Visit
https://github.com/dotslash/recent2 for more examples or to ask
questions or to report issues

positional arguments:
  pattern               optional pattern to search

optional arguments:
  -h, --help            show this help message and exit
  -n 20                 max results to return
  -C N, --context N     show N commands before and after each match in its session
  --status_num 0, -stn 0
                        int exit status of the commands to return. -1 =>
                        return all.
  --successes_only, -so
                        only return commands that exited with success
  --failures_only, -fo  only return commands that exited with failure
  -w /folder            working directory
  --cur_session_only, -cs
                        Returns commands only from current session
  -d 2016-10-01         date in YYYY-MM-DD, YYYY-MM, or YYYY format
  --return_self         Return `recent` commands also in the output
  --char_limit 200, -cl 200
                        Ignore commands longer than this.
  --env key[:val], -e key[:val]
                        Filter by shell env vars. Env vars set in
                        RECENT_ENV_VARS as comma separated list will be
                        captured.
  --hide_time, -ht      dont display time in command output
  --debug               Debug mode
  --detail              Return detailed output
  --columns COLUMNS     Comma separated columns to print if --detail is
                        passed. Valid columns are command_dt,command,pid,retur
                        n_val,pwd,session,json_data
  -re                   enable regex search pattern
  -sql                  enable sqlite search pattern
  --nocase, -nc         Ignore case when searching for patterns

To import bash history into recent db run recent-import-bash-history
```

Look at your current history using recent. Here are some examples on how to use recent.

### Basic examples

```sh
# Look for all git commands
recent git
# Look for git commit commands. Query via regexp mode.
recent -re git.*commit
# Show the two commands on each side of the last git commit in its shell session
recent "git commit" -n 1 -C 2
```

With `-C`, filters and `-n` select the matches before context is added.
Overlapping windows show each history entry once, in chronological order.
`--dedup` selects the latest occurrence of each matching command. The usual
`--char_limit` and `--return_self` settings also apply to neighboring commands.
Context queries require SQLite 3.25 or later.

### Less basic usage

- Filter commands by exit status
  1. `recent git --successes_only` or `recent git -so`
  2. `recent git --failures_only` or `recent git -fo`
  3. `recent git --status_num 1` or `recent git -stn 1` returns only the git commands that have exit status 1.
- `recent git --return_self`. By default `recent` commands are not displayed in the output. Pass the `return_self` to change that.
- `recent git -w ~/code`. This returns only the commands that were executed with `~/code` as current working directory.
- Turn off logging of history with `recent --disable`, and turn it on again with `recent --enable`.
  While logging is off `recent` tells you so, since new commands will not show up. To turn off
  logging for one shell only, run `export RECENT_DISABLE=1` in that shell.
- Filter the commands by execution date by doing `recent git -d 2019` or `recent git -d 2019-10` or `recent git -d 2019-10-04`
- By default recent prints command timestamp and the command in the output. Use `recent git --hide_time` or `recent git -ht` to hide the command timestamp. This is useful when copy-pasting commands from output.
- Copy paste errors into the shell can result in random junk coming up 
  in the bash history. While `-so` option mostly takes care of this, 
  another way to tackle this is to not show commands that are longer
  than a given limit. The default is 200. If you want longer commands,
  then do `recent git --char_limit 10000` or `recent git -cl 10000`
### Usage via sqlite

It is possible directly interact with sqlite if all the above options have failed you. See the table schema below.

```sql
CREATE TABLE commands(
  command_dt timestamp,
  command text,
  pid int,
  return_val int,
  pwd text,
  session text);
CREATE INDEX command_dt_ind on commands (command_dt);
```

- option1: `recent -sql 'command like "%git%" and command not like "%commit%"'`
- option2: You can directly play around with sqlite `sqlite3 ~/.recent.db "select * from commands limit 10"`

### Track recent's latency

Set `RECENT_LOG` to a file to record how long every `log-recent` run took.

```sh
export RECENT_LOG=~/.recent.log
```

One line is written per prompt, for example

```
2020-11-02T18:44:37Z log 66.4 8.1 logged=1 new_session=0
```

- The first number (66.4) is the total time of the run in milliseconds, starting from when
  recent started loading. This is the latency recent adds to a prompt. The time python itself
  takes to start is not included.
- The second number (8.1) is the part of it spent storing the history entry. The rest is
  startup time.
- `new_session=1` marks the first run in a new shell. The total time of those lines is the
  latency recent adds when you open a new shell.

Entries older than 7 days are dropped, and the log is kept small. To see the numbers

```sh
# Average latency added when opening a new shell
awk '/new_session=1/ {s+=$3; n++} END {if (n) print s/n " ms over " n " shells"}' ~/.recent.log
# Average time to log a history entry
awk '/logged=1/ {s+=$4; n++} END {if (n) print s/n " ms over " n " entries"}' ~/.recent.log
```

### FAQs

**Q**: Can I have a custom location to store my history sqlite file?   
**A**: Yes. Point RECENT_DB environment variable to your sqlite file.   

**Q**: I want to have a custom PROMPT_COMMAND that calls log-recent using my own logic. How do I do that?  
**A**: This is basically https://github.com/dotslash/recent2/issues/32. Set RECENT_CUSTOM_PROMPT environment variable 
       to a non empty value.

**Q**: `recent` suggests me to upgrade. Can I turn this off?   
**A**: Once in a while `recent` checks PyPI for a newer version and suggests to upgrade. The check runs
       in the background, `recent` never waits for the network. Set the RECENT_NO_VERSION_CHECK environment
       variable to a non empty value to turn it off.

## Dev installation instructions

```sh
git clone https://github.com/dotslash/recent2 && cd recent2
pip install -e .
```
