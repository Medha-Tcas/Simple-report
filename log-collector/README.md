# Log collector

Reads the growing log files of three PCs, picks out the events that matter, and puts them into one Google Sheet. It runs on one PC (the host) and has a dashboard at `http://localhost:8765`.

Needs Python 3.9 or later on the host. Nothing else has to be installed.

## Set up

1. **Create the settings file.** Run `start-collector.bat`. The first run creates `config.json` and stops.
2. **Fill in the PCs.** Open `config.json` in Notepad. For each PC give a `name` and one of these:
   - `folder`: a network share the host may read, such as `//PC1/Logs`. Write `/` instead of `\`. Share it as read-only.
   - `agent` and `agent_key`: for a PC that cannot share its folder. Copy `log_agent.py` and `start-agent.bat` to that PC, set the folder in the `.bat` file and run it. It shows the key. That PC also needs Python, and its firewall must let the host reach port 8766.
3. **Check the result.** Run `start-collector.bat --check`. It shows the events found in the newest log of each PC, and lines it does not recognise. Nothing is stored or sent.
4. **Start.** Run `start-collector.bat`. The dashboard opens.
5. **Connect the Google Sheet.** Do this once `--check` shows the right events.
   1. On the dashboard press **Copy Google script**.
   2. In a new Google Sheet open **Extensions > Apps Script**, replace everything with the copied script and save.
   3. Choose **Deploy > New deployment > Web app**, run as yourself, access **Anyone**.
   4. Put the web app URL in `config.json` under `sheet`, `url`, and start the collector again.

By default only lines written after the first start are read. Set `"start": "beginning"` on a PC before its first run to include older lines.

## The Google Sheet

| Tab | Content |
| --- | --- |
| Status | One row per PC, and when the collector last reported |
| Latest | The newest 1,000 events of all PCs, by time |
| Log | Every event, in the order it arrived |
| PC1, PC2, PC3 | The newest 5,000 events of that PC |

At 100,000 rows the Log tab is renamed "Log to (date)" and a new one is started. Do not sort or edit the PC and Latest tabs; they are formulas that show the Log tab.

## Rules

`rules` in `config.json` says how to read a line. The supplied rules are a general starting point, not made for a particular log.

- `formats` are tried in order. Use `pattern`, a regular expression with the named groups `time`, `code`, `event`, `signal`, `value`, `state`; or `columns` and `delimiter` for logs with separated columns, with `""` for a column to skip.
- `time_formats` uses Python's codes (`%d/%m/%Y %H:%M:%S`), or `epoch` / `epoch_ms`. Without a date, the date in the file name is used, else the date the file was written.
- `keep` lists what to send: an event is sent when it matches any entry. `drop` then leaves events out. The supplied rules keep lines with a fault code or a state from WARN upwards.

Each PC can have its own set: add one next to `default` and name it in that PC's `rules`. New rules apply to new lines after a restart.

## How it behaves

- Log files are opened read-only and briefly; whole files are not copied. Renamed, replaced and emptied log files are followed.
- If a PC, the network or Google is unavailable, reading or sending continues later from the same place. A batch sent twice is stored once.
- **Pause** stops reading a PC. Lines written meanwhile are read after **Resume**.
- Event times come from each PC's own clock, so keep the three clocks in step.
- Only plain text logs in UTF-8 or a similar one-byte encoding can be read. Kavach `.bin` logs cannot.

## Privacy

Only the extracted fields and the status rows go to Google. Whole lines, file names, unrecognised lines and rules stay on the host. Note that `event` can be most of a line, depending on the pattern. `config.json`, the keys and `data/` are ignored by git.

The web app address is open to anyone, but it refuses requests without the secret key in the script. The agent's connection is not encrypted, so use it only on a trusted local network. The dashboard answers only on the host itself.

## Tests

`python -m unittest tests/test_collector.py` and `node --test tests/*.test.js`
