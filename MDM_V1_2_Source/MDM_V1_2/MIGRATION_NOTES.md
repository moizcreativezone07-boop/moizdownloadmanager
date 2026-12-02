# V1.0 → V1.1 migration notes

- Database location remains `%LOCALAPPDATA%\MoizDownloadManager\downloads.db`.
- Existing columns and rows are retained. V1.1 adds `category`, `connections`, `speed_limit_bps`, `attempts` and `error` if absent.
- Previously active jobs are marked Paused on startup rather than silently resumed while the UI is loading.
- For V1.0 interrupted jobs whose partial bytes were written to the final filename, V1.1 attempts to move that file to `<filename>.mdm.part` so a range-capable server can resume it.
- Existing completed files and completed history rows are not removed.
- Back up the database and unfinished download files before the first V1.1 launch.
