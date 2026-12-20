## Benchmarks

This directory contains a shell script to run the benchmarks and a few python helper scripts.

I currently run the benchmarks on a mac laptop with SSD. When I get time, I will dockerize this
to make it easy to run the bench in more environments.

This is what the benchmarks do
- Import 200000 commands from bash history. **This is a lot** - 500 commands per day over 1 year is still < 200k
- log commands via log-recent in 3 batches, 500 per batch. So if each batch takes 50 secs, it
  means log-recent will add a latency of 0.1 secs for each command prompt.
- Run simple recent command 1000 times. So if this takes 150 secs, it means simple recent commands
  roughly take 0.15 secs to query the shell history. Given that I'm importing 200000 commands from "bash history",
  this number will be a reasonable approximation for what a user will notice. It's probably an upper bound.
- For each batch of logged commands, also record the average time of one log-recent run. This comes from
  what recent writes to `RECENT_LOG` (see "Track recent's latency" in the main README). It starts when
  recent starts loading, so the time python itself takes to start is not included.

The benchmark sets `PROMPT_COMMAND` itself. It keeps the database and the other files recent uses under `/tmp`,
so it does not depend on, or change, how recent is set up on the machine.


A more serious benchmark will need do do the following
- Measure the timing for reads/writes when the user stores a lot of environment variables
- Measure the impact of page cache. Currently for the benchmarking I reset the page cache once in
  a while. If I care about this seriously, this is not good enough.
- What if the user does not have the luxury of an SSD? I suspect there will not be much impact, as for most common
  cases, we will hit the page cache. For example, on my laptop 13% of recent.db is in page cache and most "recent"
  results will probably be in the page cache.  
  ```
  (bash) >17:21:49 ~ $ vmtouch -v ~/.recent.db
  [Oo                      o       o  o o oOO] 17/125
  
             Files: 1
       Directories: 0
    Resident Pages: 17/125  68K/500K  13.6%
           Elapsed: 0.000191 seconds

    ```

## Dependencies
- [vmtouch](https://hoytech.com/vmtouch/): To reset the page cache before some of the measurements. It is
  optional. Without it the page cache is not reset, so the results are faster than they are with a cold cache.
- python3, tabulate: Same as recent2 
  
## Results

Before and after `log-recent` read its arguments without argparse.

The two columns were measured on different machines. "Before" is what this file documented before
the change. It was measured in 2020 on a mac laptop with an SSD. "After" was measured on Linux with
python 3.14, and without vmtouch, so with a warm page cache. `results.txt` has the "After" numbers.
Because the machines are different, the difference between the columns is not only because of the
change. For example, importing and querying did not change, but they are faster in the "After" column.
The latency rows are new, so they have no "Before" number.

```
Metric          About                                                         Before      After
--------------  ------------------------------------------------------------  --------  -------
import.200000   Importing 200000 commands from bash history, in seconds       1            0.33
latency.batch1  Average time of one log-recent run in batch number 1, in ms   -            5.06
latency.batch2  Average time of one log-recent run in batch number 2, in ms   -            4.79
latency.batch3  Average time of one log-recent run in batch number 3, in ms   -            4.71
log.500.batch1  Logging 500 commands into recent. batch number 1, in seconds  34          10.67
log.500.batch2  Logging 500 commands into recent. batch number 2, in seconds  33.67       10.33
log.500.batch3  Logging 500 commands into recent. batch number 3, in seconds  32           9.67
query.1000      Querying 1000 commands from recent, in seconds                119.5       58.67
```

To see the effect of the change alone, both versions were also run on the same Linux machine, with
the runs of the two versions alternated. There, logging 500 commands took 16.33 seconds before and
10.22 seconds after. One `log-recent` run took 17.06 ms before and 4.85 ms after, measured inside recent.
