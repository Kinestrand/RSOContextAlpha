# Recording the 60-second demo GIF

The GIF shows `scripts/demo.sh` on the bundled sample project: a decision comes
back `observed`, a named validation makes it `verified`, and after the file is
edited the new sentence comes back `observed` again. Keep the GIF and `.cast`
files out of Git; attach the GIF to a release or an issue, or host it elsewhere.

The demo and the output filter below were tested. The `asciinema` and `agg`
steps were not, because neither tool was installed where these steps were written.

## Tools

- [asciinema](https://docs.asciinema.org/getting-started/) records the terminal
  to a `.cast` file. It runs on Linux and macOS; on Windows, use WSL.
- [agg](https://github.com/asciinema/agg) converts a `.cast` file to a GIF.

Install both with your package manager or from their release pages.

## Steps

1. Install RSO and put `rso-context` on PATH (see the README quickstart).
2. Open a terminal about 100 columns by 30 rows with a plain prompt:

   ```sh
   export PS1='$ '
   export TMPDIR=/tmp
   cd ~/projects/RSOContextAlpha
   clear
   ```

3. Record. The filter keeps the 27 lines that tell the story; the full JSON
   would scroll past too quickly to read.

   ```sh
   asciinema rec --idle-time-limit 2 --command "sh scripts/demo.sh | grep -E '^\\\$ |^#|display_text|trust_state|\"validator\"'" rso-demo.cast
   ```

4. Play it back and check the length. Re-record if it runs well past a minute.

   ```sh
   asciinema play rso-demo.cast
   ```

5. Convert to a GIF. Raise `--speed` to shorten it.

   ```sh
   agg --font-size 16 --speed 1.2 --idle-time-limit 2 rso-demo.cast rso-demo.gif
   ```

6. Check every frame for local paths. The demo prints its temp folder; with
   `TMPDIR=/tmp` it shows `/tmp/rso-demo.XXXXXX`. Re-record if a user or
   machine name appears.

## What to look for

- First query: `Decision: deliver the final film at 24 fps.` with `"trust_state": "observed"`.
- After `record-validation`: the same claim with `"trust_state": "verified"` and `"validator": "producer"`.
- After the edit and re-ingest: `Decision: deliver the final film at 25 fps.` with `"trust_state": "observed"`.
