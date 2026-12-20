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

Measured on Linux with python 3.14, and without vmtouch, so the page cache was warm. Each number is the
average of 3 runs of a version. The runs of the two versions were alternated, so that the machine being
busy affects both the same way. "Before" is the code before `log-recent` read its arguments without argparse.

```
Metric          About                                              Before  After
--------------  ------------------------------------------------  ------- ------
latency.batch   Average time of one log-recent run, in ms           17.06    4.85
log.500.batch   Time to log 500 commands, in seconds                16.33   10.22
import.200000  Time to import 200000 commands, in seconds           0.33    0.33
query.1000     Time to run 1000 recent commands, in seconds        58.67   58.67

```

`latency.batch` and `log.500.batch` are the average of the 3 batches. `results.txt` has each batch on its
own, for the current code.

The first results, measured in 2020 on a mac laptop with an SSD, were 32 to 34 seconds for each log.500
batch and 119.5 seconds for query.1000. They are not comparable to the numbers above, because the machine
is different.
