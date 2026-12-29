#!/usr/bin/env python
import time

# Wall clock time when recent2 started loading. This is kept above the other imports so that
# it includes the time to import them. It is used to measure how long operations take.
# See log_latency.
LOAD_STARTED_AT = time.perf_counter()

# pathlib and json are not imported when recent2 loads. log-recent runs for every prompt and
# does not need them unless RECENT_ENV_VARS is set. They are imported where they are used.
import hashlib
import os
import re
import socket
import sqlite3
import sys


class Term:
    HEADER = '\033[95m'
    OKBLUE = '\033[94m'
    OKGREEN = '\033[92m'
    WARNING = '\033[93m'
    FAIL = '\033[91m'
    ENDC = '\033[0m'
    LIGHTCYAN = '\033[1;36m'
    LIGHTGRAY = '\033[0;37m'
    YELLOW = '\033[0;33m'
    BOLD = '\033[1m'
    UNDERLINE = '\033[4m'


EXPECTED_PROMPT = 'log-recent -r $? -c "$(HISTTIMEFORMAT= history 1)" -p $$'


class DB:
    SCHEMA_VERSION = 2
    CASE_ON = "PRAGMA case_sensitive_like = true"
    GET_COMMANDS_TABLE_SCHEMA = """
        select sql
        from sqlite_master
        where type = 'table' and name = 'commands'"""
    # NOTE(dotslash): I haven't found a way to send json using ?s. So doing with string formats.
    INSERT_ROW = """
        insert into commands
            (command_dt,command,pid,return_val,pwd,session,json_data)
            values (
                datetime(?, 'unixepoch'), -- command_dt
                ?, -- command
                ?, -- pid
                ?, -- return_val
                ?, -- pwd
                ?, -- session
                {} -- json_data
            )"""
    INSERT_ROW_NO_JSON = """
        insert into commands
            (command_dt,command,pid,return_val,pwd,session,json_data)
            values (
                datetime(?, 'unixepoch'), -- command_dt
                ?, -- command
                ?, -- pid
                ?, -- return_val
                ?, -- pwd
                ?, -- session
                null -- json_data
            )"""
    INSERT_SESSION = """
        insert into sessions
            (created_dt, updated_dt, term, hostname, user, sequence, session)
            values (
                datetime('now','localtime'), datetime('now','localtime'), -- created_dt, updated_dt
                ?, -- term
                ?, -- hostname
                ?, -- user
                ?, -- sequence
                ?  -- session
            )"""
    UPDATE_SESSION = """
        update sessions
        set updated_dt = datetime('now','localtime'), sequence = ?
        where session = ?"""
    # TAIL_N_ROWS's columns (column order is same as TAIL_N_ROWS
    TAIL_N_ROWS_COLUMNS = 'command_dt,command,pid,return_val,pwd,session,json_data'.split(',')
    TAIL_N_ROWS_DEDUP_COLUMNS = 'command_dt,command'.split(',')
    TAIL_N_ROWS_TEMPLATE = """
        select command_dt,command,pid,return_val,pwd,session,json_data
        from (
            select *
            from commands
            where
            order by command_dt desc limit ?
        )
        order by command_dt"""
    TAIL_N_ROWS_TEMPLATE_DEDUP = """
        select *
        from (
            select max(command_dt) as command_dt, command
            from commands
            where
            group by command
            order by command_dt desc limit ?
        )
        order by command_dt"""
    # Select the latest matches first. A row belongs to the result if its
    # same-session window contains a match, even if several windows overlap.
    CONTEXT_TEMPLATE = """
        with candidates as (
            select rowid as id, command_dt, {occurrence} as occurrence
            from commands {filters}
        ), matches as (
            select id from candidates where occurrence = 1
            order by command_dt desc, id desc limit ?
        ), history as (
            select rowid as id, *,
                max(rowid in (select id from matches)) over (
                    partition by session order by command_dt, rowid
                    rows between ? preceding and ? following
                ) as in_context
            from commands where {visible}
        )
        select command_dt,command,pid,return_val,pwd,session,json_data
        from history where in_context order by command_dt, id"""
    GET_SESSION_SEQUENCE = """select sequence from sessions where session = ?"""

    # Setup: Create tables.
    CREATE_COMMANDS_TABLE = """
        create table if not exists commands (
            command_dt timestamp,
            command text,
            pid int,
            return_val int,
            pwd text,
            session text,
            json_data json
        )"""
    CREATE_SESSIONS_TABLE = """
        create table if not exists sessions (
            session text primary key not null,
            created_dt timestamp,
            updated_dt timestamp,
            term text,
            hostname text,
            user text,
            sequence int
        )"""
    CREATE_DATE_INDEX = """
        create index if not exists command_dt_ind
            on commands (command_dt)"""
    # Schema version
    GET_SCHEMA_VERSION = """pragma user_version"""
    UPDATE_SCHEMA_VERSION = """pragma user_version = """
    # Migrate from v1 to v2.
    MIGRATE_1_2 = "alter table commands add column json_data json"


class Session:
    @classmethod
    def session_id_string(cls, pid=None):
        # TODO(sai): Should this always be ppid?
        pid = pid or os.getppid()
        # This combination of ENV vars *should* provide a unique session
        # TERM_SESSION_ID for OS X Terminal
        # XTERM for xterm
        # TMUX, TMUX_PANE for tmux
        # STY for GNU screen
        # SHLVL handles nested shells
        seed = "{}-{}-{}-{}-{}-{}-{}".format(
            os.getenv('TERM_SESSION_ID', ''),
            os.getenv('WINDOWID', ''),
            os.getenv('SHLVL', ''),
            os.getenv('TMUX', ''),
            os.getenv('TMUX_PANE', ''),
            os.getenv('STY', ''),
            pid,
        )  # yapf: disable
        return hashlib.md5(seed.encode('utf-8')).hexdigest()

    def __init__(self, pid, sequence):
        self.sequence = sequence
        self.empty = False
        # True if log-recent has not seen this session before, i.e this is the first prompt of
        # a new shell.
        self.is_new = False
        self.id = Session.session_id_string(pid)

    def update(self, conn):
        c = conn.cursor()
        try:
            term = os.getenv('TERM', '')
            hostname = socket.gethostname()
            user = os.getenv('USER', '')
            c.execute(DB.INSERT_SESSION, [term, hostname, user, self.sequence, self.id])
            self.empty = True
            self.is_new = True
        except sqlite3.IntegrityError:
            # Carriage returns need to be ignored
            expected_sequence = c.execute(DB.GET_SESSION_SEQUENCE, [self.id]).fetchone()[0]
            if expected_sequence == int(self.sequence):
                self.empty = True
            c.execute(DB.UPDATE_SESSION, [self.sequence, self.id])
        c.close()


def migrate(cur_version, conn):
    if cur_version not in (0, 1):
        exit(Term.FAIL + ('recent: your command history database does not '
                          'match recent, please update') + Term.ENDC)

    c = conn.cursor()
    if cur_version == 1:
        # Schema version is v1. Migrate to v2.
        print(Term.WARNING + 'recent: migrating schema to version {}'.format(DB.SCHEMA_VERSION) +
              Term.ENDC)
        c.execute(DB.MIGRATE_1_2)
    else:
        print(Term.WARNING + 'recent: building schema' + Term.ENDC)
        c.execute(DB.CREATE_COMMANDS_TABLE)
        c.execute(DB.CREATE_SESSIONS_TABLE)
        c.execute(DB.CREATE_DATE_INDEX)

    c.execute(DB.UPDATE_SCHEMA_VERSION + str(DB.SCHEMA_VERSION))
    conn.commit()


# Parses history command.
# This parse the output of `HISTTIMEFORMAT= history 1`
# Format: optional_whitespace + required_sequence_number + required_whitespace + command
def parse_history(history):
    match = re.search(r'^\s*(\d+)\s+(.*)$', history, re.MULTILINE and re.DOTALL)
    if match:
        sequence, cmd = int(match.group(1)), match.group(2)
        # log command discards if the command being logged has a suffix like "my_cmd <ts>"
        # If a user copy-pastes recent output, having this timestamp will look weird.
        copied_from_recent = \
            re.search(r'^(.*)\s+# rtime@ \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$', cmd)
        if copied_from_recent:
            cmd = copied_from_recent.group(1)
        return sequence, cmd
    else:
        return None, None


def parse_date(date_format):
    if re.match(r'^\d{4}$', date_format):
        return 'strftime(\'%Y\', command_dt) = ?'
    if re.match(r'^\d{4}-\d{2}$', date_format):
        return 'strftime(\'%Y-%m\', command_dt) = ?'
    if re.match(r'^\d{4}-\d{2}-\d{2}$', date_format):
        return 'date(command_dt) = ?'
    else:
        print("Invalid date passed to -d")
        sys.exit(1)


def create_connection():
    recent_db = os.getenv('RECENT_DB', os.environ['HOME'] + '/.recent.db')
    conn = sqlite3.connect(recent_db, uri=recent_db.startswith("file:"))
    build_schema(conn)
    return conn


def build_schema(conn):
    try:
        c = conn.cursor()
        current = c.execute(DB.GET_SCHEMA_VERSION).fetchone()[0]
        if current != DB.SCHEMA_VERSION:
            migrate(current, conn)
    except (sqlite3.OperationalError, TypeError):
        migrate(0, conn)


# Bash hands over the command line and the environment as raw bytes. Python decodes them
# with surrogateescape, so invalid utf-8 (like a truncated multibyte char after an ssh
# connection drops) arrives here as lone surrogates (e.g '\udc9d'). sqlite cannot store those.
# Convert them to valid unicode before storing.
# https://github.com/dotslash/recent2/issues/27
def to_valid_unicode(text):
    # Encoding maps the lone surrogates back to the original bytes. Decoding then replaces
    # the bytes that are not valid utf-8 with the unicode replacement char.
    return text.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')


def envvars_to_log():
    envvar_whitelist = {k.strip() for k in os.getenv('RECENT_ENV_VARS', '').split(',') if k.strip()}
    if envvar_whitelist:
        # Only the patterns in RECENT_ENV_VARS need pathlib.
        from pathlib import Path

    def is_var_interesting(name: str):
        # Anything starting with RECENT_ is welcome.
        if name.startswith("RECENT_"):
            return True
        for interesting_var in envvar_whitelist:
            # if name matches glob(interesting_var) then we will store it.
            # E.g - CONDA_* => we are interested in all env vars that start with CONDA_.
            if Path(name).match(interesting_var):
                return True
        return False

    return {
        to_valid_unicode(k): to_valid_unicode(v)
        for k, v in os.environ.items()
        if is_var_interesting(k)
    }  # yapf: disable


DEFAULT_DISABLE_FILE = '~/.recent_disabled'


def logging_disabled():
    """Returns True if logging of history is turned off with recent --disable, or with the
    RECENT_DISABLE environment variable. https://github.com/dotslash/recent2/issues/46"""
    # This runs for every prompt. pathlib is not used here because importing it costs a few
    # ms per prompt.
    marker = os.path.expanduser(os.environ.get('RECENT_DISABLE_FILE', DEFAULT_DISABLE_FILE))
    return bool(os.environ.get('RECENT_DISABLE')) or os.path.exists(marker)


def logging_disabled_marker():
    """recent --disable creates this file to turn logging off. recent --enable removes it."""
    from pathlib import Path
    return Path(os.environ.get('RECENT_DISABLE_FILE', DEFAULT_DISABLE_FILE)).expanduser()


LOGGING_TURNED_OFF = ('recent: logging of history is turned off. '
                      'Run `recent --enable` to turn it back on')


def turn_logging_on_or_off(enable):
    """Turns logging of history on or off. See recent --disable and recent --enable."""
    marker = logging_disabled_marker()
    if enable:
        try:
            marker.unlink()
        except FileNotFoundError:
            pass
        print(Term.OKGREEN + 'recent: logging of history is turned on' + Term.ENDC)
    else:
        marker.touch()
        print(Term.WARNING + LOGGING_TURNED_OFF + Term.ENDC)


# Returns (return_value, command, pid): the arguments of log-recent.
def parse_log_args(argv):
    """Returns (return_value, command, pid) from the arguments of log-recent."""
    # bash calls log-recent for every prompt as
    #   log-recent -r $? -c "$(HISTTIMEFORMAT= history 1)" -p $$
    # Building an argparse parser takes about 17 ms on python 3.14, because it imports
    # shutil, dataclasses, inspect and more. That is about half of what log-recent does. So
    # the arguments are read directly when they have exactly this shape.
    if len(argv) == 6 and argv[0] == '-r' and argv[2] == '-c' and argv[4] == '-p':
        try:
            return int(argv[1]), argv[3], int(argv[5])
        except ValueError:
            # e.g -r is not a number. argparse reports the error below.
            pass
    # Anything else, e.g --help, the arguments in a different order, or a value that is not
    # an integer, is left to argparse.
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('-r',
                        '--return_value',
                        help='Command return value. Set to $?',
                        default=0,
                        type=int)
    parser.add_argument('-c', '--command', help='Set to $(HISTTIMEFORMAT= history 1)', default='')
    parser.add_argument('-p', '--pid', help='Shell pid. Set to $$', default=0, type=int)
    args = parser.parse_args(argv)
    return args.return_value, args.command, args.pid


# Entry point to recent-log command.
def log(args_for_test=None):
    if logging_disabled():
        # Logging is turned off with recent --disable or RECENT_DISABLE. Do nothing. This
        # runs for every prompt, so do not do anything slow before this check.
        return
    return_value, history_line, pid = parse_log_args(
        args_for_test if args_for_test is not None else sys.argv[1:])

    sequence, command = parse_history(history_line)
    pwd = os.getenv('PWD', '')

    if not sequence or not command:
        print(Term.WARNING + ('recent: cannot parse command output, please check your bash '
                              'trigger looks like this:') + Term.ENDC)
        exit("""export PROMPT_COMMAND='{}'""".format(EXPECTED_PROMPT))
    log_command(command=command, pid=pid, sequence=sequence, return_value=return_value, pwd=pwd)


def log_command(command, pid, sequence, return_value, pwd):
    entry_started_at = time.perf_counter()
    conn = create_connection()
    session = Session(pid, sequence)
    session.update(conn)

    if not session.empty:
        c = conn.cursor()
        env = envvars_to_log()
        if env:
            # json is only needed when env vars were captured.
            import json
            json_data = "json('{}')".format(json.dumps({'env': env}))
        else:
            # Nothing was captured. This is the text json.dumps({'env': {}}) gives, without
            # importing json, which costs a few ms per prompt.
            json_data = "json('{\"env\": {}}')"
        # We pass current time instead of using 'now' in sql to mock this value.
        c.execute(DB.INSERT_ROW.format(json_data), [
            int(time.time()), to_valid_unicode(command), pid, return_value,
            to_valid_unicode(pwd), session.id
        ])  # yapf: disable

    conn.commit()
    conn.close()
    log_latency(entry_started_at, not session.empty, session.is_new)


# Latency logs (https://github.com/dotslash/recent2/issues/54). Set RECENT_LOG to a file to
# record how long every log-recent run took. One line is written per run, e.g
#   2020-11-02T18:44:37Z log 66.4 8.1 logged=1 new_session=0
# - total_ms (66.4 above) is the wall time of the run, starting from when recent2 started
#   loading. The time python itself takes to start is not included. entry_ms (8.1) is the
#   part of it spent storing the history entry. The rest is startup.
# - A new shell runs log-recent for its first prompt, before the user runs any command in it.
#   Those lines have new_session=1. total_ms of those lines is the latency recent adds when
#   opening a new shell.
# Old entries are dropped so that the log does not keep growing.
LOG_RETENTION_DAYS = 7
LOG_MAX_BYTES = 1024 * 1024
# A line starts with a utc timestamp like 2020-11-02T18:44:37Z
LOG_LINE_START = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ')


def utc_timestamp(epoch_secs):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(epoch_secs))


def prune_latency_log(path, cutoff):
    """Drops the entries written before cutoff (a utc timestamp). If the log is still larger
    than LOG_MAX_BYTES, keeps only its newest entries."""
    with open(path) as f:
        lines = f.readlines()
    kept = []
    size = 0
    # Entries are in chronological order. Walk back from the newest one until an entry is too
    # old, or the log is small enough.
    for line in reversed(lines):
        if size > LOG_MAX_BYTES / 2:
            break
        if not LOG_LINE_START.match(line):
            continue  # Drop corrupt lines.
        if line[:20] < cutoff:
            break
        kept.append(line)
        size += len(line)
    with open(path, 'w') as f:
        f.writelines(reversed(kept))


def log_latency(entry_started_at, entry_logged, new_session):
    """Appends how long this log-recent run took to the file set in RECENT_LOG. Does nothing if
    RECENT_LOG is not set."""
    log_file = os.getenv('RECENT_LOG')
    if not log_file:
        return
    now = time.time()
    total_ms = (time.perf_counter() - LOAD_STARTED_AT) * 1000
    entry_ms = (time.perf_counter() - entry_started_at) * 1000
    line = (f'{utc_timestamp(now)} log {total_ms:.1f} {entry_ms:.1f} '
            f'logged={int(entry_logged)} new_session={int(new_session)}\n')
    try:
        # Only RECENT_LOG needs pathlib.
        from pathlib import Path
        log_file = Path(log_file).expanduser()
        with open(log_file, 'a+') as f:
            f.seek(0)
            first_line = f.readline()
            # Timestamps are utc and have a fixed width, so they can be compared as strings.
            cutoff = utc_timestamp(now - LOG_RETENTION_DAYS * 24 * 60 * 60)
            is_valid = LOG_LINE_START.match(first_line) is not None
            too_old = bool(first_line) and (not is_valid or first_line[:20] < cutoff)
            too_big = os.fstat(f.fileno()).st_size > LOG_MAX_BYTES
            if too_old or too_big:
                prune_latency_log(log_file, cutoff)
            f.write(line)
    except OSError:
        # A problem with the latency log must never stop recent from logging a command.
        pass


# Imports bash_history into RECENT_DB
# Entry point to recent-import-bash-history command.
def import_bash_history_entry_point(args_for_test=None):
    import argparse
    from pathlib import Path
    description = ('recent-import-bash-history imports bash_history into ~/.recent.db. '
                   'Run `recent -h` for info about recent command.')
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument('-f',
                        help='Force import bash history ignoring previous imports',
                        action='store_true')
    args = parser.parse_args(args_for_test)
    import_marker = Path(
        os.environ.get("RECENT_TEST_IMPORT_FILE", "~/.recent_imported_bash_history"))
    import_marker = import_marker.expanduser().absolute()
    print(import_marker)
    if not args.f and import_marker.exists():
        print(Term.FAIL +
              'recent-import-bash-history failed: Bash history already imported into ~/.recent.db')
        print('Run the command with -f option if you are absolutely sure.' + Term.ENDC)
        parser.print_help()
        sys.exit(1)
    import_bash_history()
    import_marker.touch()


def import_bash_history():
    from pathlib import Path
    # Construct history from bash_history.
    # Example bash_history. The history has 3 entries. First entry has no timestamp attached to it.
    # The next 2 entries have timestamp attached to them. The last entry has some unknown comment
    # which we will ignore.
    """
    ls /
    #1571012545
    echo foo
    #1571012560
    #useless comment that should be ignored.
    cat bar
    """
    history = []
    # Phase 1 starts: After this phase history will be like this
    # [(-1, "ls /"), # This entry has no timestamp.
    #  (1571012545, "echo foo"),
    #  (1571012560, "cat bar")]
    last_ts = -1
    histfile = Path(os.environ.get("HISTFILE", "~/.bash_history")).expanduser()
    if not histfile.exists():
        return
    for line in histfile.read_text().splitlines():
        if not line:
            continue
        if line[0] == '#':
            try:
                last_ts = int(line[1:].strip())
            except Exception:
                # Ignore the exception.
                pass
            continue
        history.append([last_ts, line.strip()])

    # Phase 2 starts: After this phase history will be like this
    # [(1571012545, "ls /"), # Timestamp for this comes from its next entry
    #  (1571012545, "echo foo"),
    #  (1571012560, "cat bar")]
    last_ts = -1
    for i in range(len(history) - 1, -1, -1):
        if history[i][0] == -1 and last_ts != -1:
            history[i][0] = last_ts
        elif history[i][0] != -1 and last_ts == -1:
            last_ts = history[i][0]
    # Add the history entries into recent's DB.
    conn = create_connection()
    import random
    # Create a session with a random -ve pid and random -ve sequence id.
    pid = -random.randint(1, 10000000)
    session = Session(pid=pid, sequence=-random.randint(1, 10000000))
    session.update(conn)
    for cmd_ts, cmd in history:
        c = conn.cursor()
        c.execute(DB.INSERT_ROW_NO_JSON, [
            cmd_ts, cmd, pid,
            # exit status=-1, working directory=/unknown
            -1, "/unknown", session.id])  # yapf: disable
    conn.commit()
    conn.close()


# Returns a list of queries to run for the given args
# Return type: List(Pair(query, List(query_string)))
def query_builder(args, failure_exit_func):
    if args.context < 0:
        print(Term.FAIL + '--context must be non-negative' + Term.ENDC)
        failure_exit_func(1)
    if args.re and args.sql:
        print(Term.FAIL + 'Only one of -re and -sql should be set' + Term.ENDC)
        failure_exit_func(1)
    num_status_filter = sum(
        1 for x in [args.successes_only, args.failures_only, args.status_num != -1] if x)
    if num_status_filter > 1:
        print(Term.FAIL + ('Only one of --successes_only, --failures_only and '
                           '--status_num has to be set') + Term.ENDC)
        failure_exit_func(1)
    query = DB.TAIL_N_ROWS_TEMPLATE_DEDUP if args.dedup else DB.TAIL_N_ROWS_TEMPLATE
    filters = []
    parameters = []
    if args.cur_session_only:
        filters.append('session = ?')
        parameters.append(Session.session_id_string())
    if args.successes_only:
        filters.append('return_val = 0')
    if args.failures_only:
        filters.append('return_val <> 0')
    if args.status_num != -1:
        filters.append('return_val == ?')
        parameters.append(args.status_num)
    # Hidden commands should neither appear in context nor consume a slot.
    visible = ['length(command) <= ?']
    if not args.return_self:
        visible.append("command not like 'recent%'")
    if args.pattern:
        if args.re:
            filters.append('command REGEXP ?')
            parameters.append(args.pattern)
        elif args.sql:
            filters.append(args.pattern)
        else:
            filters.append('command like ?')
            parameters.append('%' + args.pattern + '%')
    if args.w:
        from pathlib import Path
        filters.append('pwd = ?')
        parameters.append(str(Path(args.w).expanduser().absolute()))
    if args.d:
        filters.append(parse_date(args.d))
        parameters.append(args.d)
    for env_var in args.env:
        split = env_var.split(":")
        if len(split) == 1:
            filters.append('json_extract(json_data, "$.env.{}") is not null'.format(split[0]))
        else:
            filters.append('json_extract(json_data, "$.env.{}") = ?'.format(split[0]))
            parameters.append(split[1])
    filters.extend(visible)
    parameters.append(args.char_limit)
    try:
        n = int(args.n)
        parameters.append(n)
    except:
        exit(Term.FAIL + '-n must be a integer' + Term.ENDC)
    where = 'where ' + ' and '.join(filters) if len(filters) > 0 else ''

    ret = []
    if not args.nocase:
        # No params required for case on query.
        ret.append((DB.CASE_ON, []))
    if args.context:
        occurrence = '1'
        if args.dedup:
            occurrence = ('row_number() over (partition by command '
                          'order by command_dt desc, rowid desc)')
        query = DB.CONTEXT_TEMPLATE.format(filters=where, occurrence=occurrence,
                                           visible=' and '.join(visible))
        parameters.extend([args.context, args.context, args.char_limit])
    else:
        query = query.replace('where', where)
    ret.append((query, parameters))
    return ret


# Returns true if `item` matches `expr`. Used as sqlite UDF.
def regexp(expr, item):
    reg = re.compile(expr)
    return reg.search(item) is not None


def make_arg_parser_for_recent():
    # argparse is not imported when recent2 loads. log-recent, which runs for every prompt,
    # does not need it for the arguments bash passes. See parse_log_args.
    import argparse
    project_url = Term.UNDERLINE + 'https://github.com/dotslash/recent2' + Term.ENDC
    discussions_url = Term.UNDERLINE + 'https://github.com/dotslash/recent2/discussions' + Term.ENDC
    description = ('recent is a convenient way to query bash history. '
                   'Visit {} for more examples or to report issues. '
                   'Ask questions or start a discussion at {}').format(
                       project_url, discussions_url)
    epilog = 'To import bash history into recent db run {}'.format(Term.UNDERLINE +
                                                                   'recent-import-bash-history' +
                                                                   Term.ENDC)
    parser = argparse.ArgumentParser(description=description, epilog=epilog)
    parser.add_argument('pattern', nargs='?', default='', help='optional pattern to search')
    parser.add_argument('-n', metavar='20', help='max results to return', default=20)
    parser.add_argument('-C', '--context', type=int, default=0, metavar='N',
                        help='show N commands before and after each match in its session')

    # Filters for command success/failure.
    parser.add_argument('--status_num',
                        '-stn',
                        metavar='0',
                        help='int exit status of the commands to return. -1 => return all.',
                        default=-1)
    parser.add_argument('--successes_only',
                        '-so',
                        help='only return commands that exited with success',
                        action='store_true')
    parser.add_argument('--failures_only',
                        '-fo',
                        help='only return commands that exited with failure',
                        action='store_true')
    # Other filters/options.
    parser.add_argument('-w', metavar='/folder', help='working directory', default='')
    parser.add_argument('--cur_session_only',
                        '-cs',
                        help='Returns commands only from current session',
                        action='store_true')
    parser.add_argument('-d',
                        metavar='2016-10-01',
                        help='date in YYYY-MM-DD, YYYY-MM, or YYYY format',
                        default='')
    parser.add_argument('--return_self',
                        help='Return `recent` commands also in the output',
                        action='store_true')
    parser.add_argument('--char_limit',
                        '-cl',
                        metavar='200',
                        type=int,
                        help='Ignore commands longer than this.',
                        default=400)
    parser.add_argument('--env',
                        '-e',
                        action='append',
                        help=('Filter by shell env vars. Env vars set in RECENT_ENV_VARS '
                              'as comma separated list will be captured.'),
                        metavar='key[:val]',
                        default=[])
    parser.add_argument('--dedup', action='store_true', help=('ok'))

    # Turn logging of history off and on. See logging_disabled.
    on_or_off = parser.add_mutually_exclusive_group()
    on_or_off.add_argument('--disable',
                           action='store_true',
                           help='Turn off logging of history until recent --enable is run')
    on_or_off.add_argument('--enable', action='store_true', help='Turn logging of history back on')

    # CONTROL OUTPUT FORMAT
    # Hide time. This makes copy-pasting simpler.
    parser.add_argument('--hide_time',
                        '-ht',
                        help='dont display time in command output',
                        action='store_true')
    parser.add_argument('--time_first', '-tf', help='Print time first', action='store_true')
    parser.add_argument('--debug', help='Debug mode', action='store_true')
    parser.add_argument('--detail', help='Return detailed output', action='store_true')
    parser.add_argument(
        '--columns',
        help=('Comma separated columns to print if --detail is passed. Valid columns are '
              'command_dt,command,pid,return_val,pwd,session,json_data'),
        default="command_dt,command,json_data")

    # Query type - regex/sql.
    parser.add_argument('-re', help='enable regex search pattern', action='store_true')
    parser.add_argument('-sql', help='enable sqlite search pattern', action='store_true')
    parser.add_argument('--nocase',
                        '-nc',
                        help='Ignore case when searching for patterns',
                        action='store_true')
    return parser


def check_prompt(debug):
    if os.environ.get('RECENT_CUSTOM_PROMPT'):
        if debug:
            print("RECENT_CUSTOM_PROMPT is set. Not checking prompt")
        return
    actual_prompt = os.environ.get('PROMPT_COMMAND', '')
    export_prompt_cmd = '''export PROMPT_COMMAND='{}' '''.format(EXPECTED_PROMPT)
    if EXPECTED_PROMPT not in actual_prompt:
        print(Term.BOLD + "PROMPT_COMMAND env variable is not set. " +
              "Add the following line to .bashrc or .bash_profile" + Term.ENDC)
        sys.exit(Term.UNDERLINE + export_prompt_cmd + Term.ENDC)


def tty_width():
    import shutil
    sz = shutil.get_terminal_size(fallback=(0, 0))
    return sz.columns


def pad(raw_text, print_text):
    allowed_width = min(tty_width() - 30, 50)
    to_pad = max(allowed_width - len(raw_text), 0)
    return print_text + (' ' * to_pad)


# A stored command can contain chars the terminal cannot display (e.g an emoji on a
# latin-1 terminal). Print a replacement char for them instead of crashing with
# UnicodeEncodeError. https://github.com/dotslash/recent2/issues/27
def make_output_tolerant():
    if hasattr(sys.stdout, 'reconfigure'):  # Only python 3.7+ has reconfigure.
        sys.stdout.reconfigure(errors='replace')


def handle_recent_command(args, failure_exit_func):
    make_output_tolerant()
    if args.disable or args.enable:
        # Nothing else to do. Do not check the prompt or the database for this.
        turn_logging_on_or_off(args.enable)
        return
    check_prompt(args.debug)  # Fail the command if PROMPT_COMMAND is not set
    if logging_disabled():
        # Tell the user why new commands do not show up. stderr, so that the output of recent
        # can still be copied and piped.
        if os.environ.get('RECENT_DISABLE'):
            message = 'recent: RECENT_DISABLE is set, so history is not logged'
        else:
            message = LOGGING_TURNED_OFF
        print(Term.WARNING + message + Term.ENDC, file=sys.stderr)
    # Reject invalid filters before opening a database connection.
    queries = query_builder(args, failure_exit_func)
    conn = create_connection()
    # Install REGEXP sqlite UDF.
    conn.create_function("REGEXP", 2, regexp)
    # Register the queries executed. (Replace new lines with spaces in the query)
    queries_executed = []

    def update_queries_executed(inp):
        if inp == DB.GET_COMMANDS_TABLE_SCHEMA:
            return
        trans = inp.replace('\n', ' ')
        queries_executed.append(trans)

    conn.set_trace_callback(update_queries_executed)
    c = conn.cursor()
    detail_results = []
    columns_to_print = set(args.columns.split(','))
    columns_to_print.update(['command_dt', 'command', 'return_val'])
    for query, parameters in queries:
        for row in c.execute(query, parameters):
            query_columns = (DB.TAIL_N_ROWS_DEDUP_COLUMNS
                             if args.dedup and not args.context else DB.TAIL_N_ROWS_COLUMNS)
            row_dict = {
                query_columns[i]: row[i]
                for i in range(len(row))
                if query_columns[i] in columns_to_print
            }
            if 'command_dt' not in row_dict or 'command' not in row_dict:
                # Why would we have these entries?
                continue
            if args.detail:
                detail_results.append(row_dict)
                continue
            colored_cmd = row_dict['command']
            if row_dict.get('return_val', 0) > 0:
                # Show failed commands in red.
                # We do > 0 because for commands we got via import_bash_history, the return_val
                # is negative
                colored_cmd = Term.FAIL + colored_cmd + Term.ENDC
            if args.hide_time:
                print(colored_cmd)
            if not args.hide_time:
                cmd_time = row_dict["command_dt"]
                if args.time_first:
                    print(f'{Term.YELLOW}{cmd_time}{Term.ENDC} {colored_cmd}')
                else:
                    padded_cmd = pad(raw_text=row_dict['command'], print_text=colored_cmd)
                    print(f'{padded_cmd} # rtime@ {Term.YELLOW}{cmd_time}{Term.ENDC}')
    if args.detail:
        if 'json_data' not in columns_to_print:
            # tabulate is only needed here, so it is not imported at startup. log-recent, which
            # runs for every prompt, does not need it at all.
            from tabulate import tabulate
            print(tabulate(detail_results, headers="keys"))
        else:
            for res in detail_results:
                for k, v in res.items():
                    print(Term.BOLD + Term.OKBLUE + k + Term.ENDC + ": " + str(v))
                print("---------------------------------")

    if args.debug:
        schema = None
        for row in c.execute(DB.GET_COMMANDS_TABLE_SCHEMA, []):
            schema = row[0]
        print("=========DEBUG=========")
        print("---SCHEMA---")
        print(schema)
        print("---QUERIES---")
        print("To replicate(ish) this output run the following sqlite command")
        print("""sqlite3 ~/.recent.db "{}" """.format('; '.join(queries_executed)))
    conn.close()
    check_latest_version()


# Version check (https://github.com/dotslash/recent2/issues/50). recent checks PyPI for a newer
# version once in a while and suggests to upgrade. The check needs the network, so it runs in a
# detached background process and recent never waits for it. The result is saved in a small
# file and suggested the next time recent runs. Set RECENT_NO_VERSION_CHECK to turn this off.
VERSION_CHECK_INTERVAL_DAYS = 7
VERSION_CHECK_TIMEOUT_SECS = 5
LATEST_VERSION_URL = 'https://pypi.org/pypi/recent2/json'


def version_check_state_path():
    from pathlib import Path
    return Path(os.environ.get('RECENT_VERSION_CHECK_FILE', '~/.recent_version_check')).expanduser()


def read_version_check_state():
    """Returns the saved state of the version check, e.g {"last_checked": 1604323477,
    "latest": "1.1.0", "notified": true}. Returns {} if there is no usable state."""
    import json
    try:
        state = json.loads(version_check_state_path().read_text())
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def write_version_check_state(state):
    import json
    try:
        version_check_state_path().write_text(json.dumps(state))
    except OSError:
        # e.g a read only home. Not saving the state is not a problem. The version will be
        # checked again later.
        pass


def is_newer_version(version, other_version):
    """Returns True if a version like 1.10.0 is newer than other_version like 1.9.9."""
    def numbers(v):
        try:
            return tuple(int(part) for part in v.split('.'))
        except (AttributeError, ValueError):
            return None

    version, other_version = numbers(version), numbers(other_version)
    return version is not None and other_version is not None and version > other_version


def installed_version():
    """Returns the version of recent2 that is installed, or None if it cannot be found."""
    try:
        from importlib.metadata import PackageNotFoundError, version
    except ImportError:  # python < 3.8
        try:
            import pkg_resources
            return pkg_resources.get_distribution('recent2').version
        except Exception:
            return None
    try:
        return version('recent2')
    except PackageNotFoundError:
        return None


def fetch_latest_version():
    """Returns the latest version of recent2 on PyPI."""
    import json
    import urllib.request
    with urllib.request.urlopen(LATEST_VERSION_URL, timeout=VERSION_CHECK_TIMEOUT_SECS) as response:
        return json.loads(response.read().decode('utf-8'))['info']['version']


def update_latest_version():
    """Checks PyPI for the latest version and saves it. This runs in the background process
    started by check_latest_version."""
    try:
        latest = fetch_latest_version()
    except (OSError, ValueError, KeyError):
        # e.g there is no network, or PyPI did not answer properly. The version will be
        # checked again later.
        return
    state = read_version_check_state()
    state.setdefault('last_checked', time.time())
    state['latest'] = latest
    state['notified'] = False
    write_version_check_state(state)


def start_version_check_in_background():
    """Starts a process that checks PyPI for the latest version. The process is detached, so
    recent does not wait for the network."""
    if not sys.executable:
        return
    import subprocess
    try:
        options = {'start_new_session': True}
        if os.name == 'nt':
            options = {
                'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            }
        subprocess.Popen([sys.executable, '-c', 'import recent2; recent2.update_latest_version()'],
                         stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         **options)
    except OSError:
        # e.g python cannot be started. The version will be checked again later.
        pass


def check_latest_version():
    """Suggests upgrading if a newer version of recent was found. If the last check was a
    while ago, starts a background check for a newer version."""
    if os.environ.get('RECENT_NO_VERSION_CHECK'):
        return
    now = time.time()
    state = read_version_check_state()
    if not state:
        # recent was installed, or the state was lost, recently. There is no need to check yet.
        write_version_check_state({'last_checked': now})
        return
    if state.get('latest') and not state.get('notified'):
        # The background check found a version. Suggest it only once, and only if it is newer
        # than the installed one. e.g the user may have upgraded since the check.
        current = installed_version()
        if current and is_newer_version(state['latest'], current):
            message = ('recent: version {} is available. Upgrade with '
                       '`pip3 install --upgrade recent2`').format(state['latest'])
            # Go to stderr so that the output of recent can still be copied and piped.
            print(Term.WARNING + message + Term.ENDC, file=sys.stderr)
        state['notified'] = True
        write_version_check_state(state)
    if now - state.get('last_checked', 0) > VERSION_CHECK_INTERVAL_DAYS * 24 * 60 * 60:
        state['last_checked'] = now
        # Save this before starting the check. If the check fails, e.g python cannot be
        # started, it is not retried until the next interval.
        write_version_check_state(state)
        start_version_check_in_background()


def main():
    parser = make_arg_parser_for_recent()
    args = parser.parse_args()
    handle_recent_command(args, parser.exit)


if __name__ == '__main__':
    print("=================")
    print("Executing recent from __main__.")
    print("This means recent2 is being run via `python recent2.py`")
    print("=================")
    main()
