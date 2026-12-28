# Media index (titles): what to know before changing it

## What it is for

It answers two questions. Which show or film is this folder, whether Sonarr or
Radarr knows it or not: the **Titles** list on the Media index page. And does the
media server hold what Sonarr and Radarr hold: the **Library** tab. Nothing here
copies a file or reads the remote server's disk. The video files under each title
are in [file history](file-history.md). Asking Sonarr and Radarr, and the scanner
that fetches missed episodes, are in [Integrations](integrations.md). Explore has
its own comparison, against the remote disk ([Explore](explore.md)).

## How it flows

**Titles.** One row per show or film in `media_title`. Rows come from four places:

1. A Sonarr or Radarr webhook records its title before any file has arrived.
2. A sync tells the title which folder it used.
3. **Scan folders** (`MediaTitlesService._run`), pressed by an admin, does four
   passes: Sonarr's and Radarr's lists, the library folders, TMDB, posters.
4. Recording a video in the [file history](file-history.md) makes a local title for a
   folder nobody lists (`_title_id`).

`source` says who knows the title: `sonarr`, `radarr` or `local`. `presence` is
worked out from the folder: here, only in Sonarr or Radarr, or gone.

**Library tab.**

1. `library_view` sets Sonarr's or Radarr's list beside the folders here and judges
   each title with `_judge`. It asks nothing per title.
2. Opening one title asks for its episodes and files and compares them one by one
   (`services/library_compare.py`).
3. The list then uses that exact answer for `EXACT_TTL_SECONDS` (10 minutes),
   unless the service has imported something since.
4. The tab copies nothing by itself. **Get** asks Explore for a plan. **Copy the
   series** or **Copy the film** starts an ordinary sync, and is shown only when
   nothing of the title is here.

## Rules that must hold

1. A service title is known by its TVDB id (Sonarr) or TMDB id (Radarr). The
   service's own row id is a cache: a title removed and added again gets a new one.
   (`test_a_removed_and_re_added_title_keeps_its_row`,
   `test_a_stale_service_id_can_be_dropped`)
2. The folder is stored on the title and never worked out again from the name.
   Two titles never share a folder. (`test_two_service_titles_never_share_a_folder`)
   The scan and the Library tab learn a folder by name and year, only when exactly one
   fits and no other title could own it. If one could, the tab says it cannot tell and
   what to do. (`test_a_service_title_finds_its_folder_by_name_and_year`,
   `test_the_year_in_the_folder_name_keeps_them_apart`,
   `test_a_folder_with_no_year_is_not_guessed_at`,
   `test_a_folder_two_films_could_own_is_given_to_neither`)
3. When Sonarr or Radarr starts to list a local title, the two rows become one and
   keep the history. (`test_sonarr_adding_a_local_title_takes_over_its_row`,
   `test_a_service_title_learning_its_folder_merges_the_local_row`)
4. An empty value never blanks a known one.
   (`test_an_empty_value_never_overwrites_a_known_one`) A title its service no longer
   lists is flagged, not deleted.
   (`test_titles_absent_from_the_service_are_flagged_not_deleted`)
5. One TMDB entry belongs to one title. A film and a show may share a number.
   (`test_one_tmdb_id_belongs_to_one_title`,
   `test_a_film_and_a_show_can_share_a_number`)
6. A stronger claim takes the TMDB id from a weaker one. From weak to strong:
   automatic search, Sonarr or Radarr, an admin's pick. Nothing automatic replaces a
   pick, and one pick cannot take the entry of another.
   (`test_a_persons_pick_is_never_replaced_by_anything_automatic`,
   `test_a_stronger_claim_takes_the_id_from_a_weaker_one`,
   `test_a_refused_pick_names_the_other_folder`)
7. The search by name accepts only the one result with the same name and year. A
   folder without a year needs one result of that name. The rest wait for an admin.
   (`ClearMatchTests`)
8. "Not on TMDB" stops the search until an admin asks again.
   (`test_no_match_is_remembered_and_search_again_forgets_it`)
9. A second folder that turns out to be the same show is named as such, not left as
   "not looked up". A pick never moves files. (`SplitTests`)
10. A library folder that reads as empty is an unmounted disk. Its titles are left
    alone. (`test_a_removed_folder_is_forgotten_but_an_empty_library_is_not_trusted`)
11. A title whose folder is gone keeps its row, unless it was local and nothing
    points at it. (`test_a_local_row_whose_folder_is_gone_is_removed`,
    `test_a_local_title_whose_folder_went_keeps_its_history_as_gone`)
12. One scan at a time. (`test_the_scan_cannot_run_twice`)
13. The Library tab reads what is here from the disk, never from past syncs.
    (`test_presence_is_read_from_the_disk_not_the_transfer_log`)
14. A file is the same one when the size is the same. The name decides only when a
    size is missing. (`test_a_renamed_file_of_the_same_size_is_in_sync`) A file
    edited here counts at its size before the edit.
    (`test_an_edited_film_reads_in_sync`, `test_an_edited_episode_reads_in_sync`)
15. Files only here are never a fault, Specials never decide a title's state, and a
    title the service holds no files for is not judged.
    (`test_kept_only_here_after_a_cleanup_is_not_a_problem`,
    `test_specials_are_compared_but_never_decide_the_verdict`,
    `test_a_title_the_service_holds_no_files_for_is_not_judged`)
16. An episode one folder too deep is "needs repair", not missing.
    (`test_an_episode_only_a_nested_copy_holds_is_nested_not_missing`)
17. "Is Sonarr still downloading this season" (`in_flight_for_season`) may answer
    "unknown" but never fails the sync that asks. (`GateFallbackTests` covers the
    service's answers; the wrapper has no direct test)

## Decisions

| Decided | Why | Dropped |
|---|---|---|
| One table for every title, from both sides (operator, 2026-11-27) | About half of the folders had no row, so the old table could not be the parent of the files | Keeping the table for Sonarr and Radarr titles only, which was the choice on 2026-11-24 |
| A TMDB id on every title (operator, 2026-11-27) | It is the one id a show, a film and a folder nobody lists can all have | |
| Named `media_title`; it was `media_item` (operator, 2026-11-27) | The old name did not say what it holds | |
| Titles with no folder here stay in the table but not in the Titles list | A webhook needs the row before a file arrives, and Seerr's arrivals use it | |
| Its own page, not a Settings tab (operator, 2026-11-29) | It is used, not set up once | |
| The folder is stored once | Guessing it from names found almost none in one table and a third in another | Working it out at each place |
| No "in sync" is stored | Wrong as soon as something changes outside DragonCP | |
| The Library list is judged from counts, sizes and recent imports | One question per title would be hundreds at each opening | |
| At most 4 TMDB requests a second, three tries each | TMDB's connection is sometimes cut from the media server | |
| Only the poster's path is kept; the browser loads the picture from TMDB | reason not recorded | |
| **Copy the series** and **Copy the film** ask first, saying what is copied and how big it is (operator, 2026-10-21) | One press must not start a copy of a whole title | |

## Traps

- **A new table that points at a title must be added to `CHILD_LINKS`** in
  `models/media_title.py`. Without it a merge leaves its rows pointing at nothing,
  and the scan may delete a title that is in use.
- A folder without a year that was stored for the wrong one of two titles stays with
  it: a stored folder wins over any name. Put the right year in the folder's name and
  run Scan folders.
- Row ids differ between production and the beta. Never carry one across.
- The list is cheap, so it can miss things. It matches sizes only for seasons where
  the service holds `SIZE_MATCH_LIMIT` (3) episodes or fewer, and sees imports of
  the last `IMPORT_WINDOW` (14 days). Opening the title gives the exact answer.
- Fewer files in Sonarr than here is normal: the remote server is cleaned up after
  a sync.
- The disk is read again after 60 seconds (`CACHE_SECONDS`), so a new file shows
  late. Opening a title always reads its folder.
- Each title is searched on TMDB once. A search that got no answer is asked again at
  the next scan. Three in a row without an answer stop the pass (`GIVE_UP_AFTER`).
- The TMDB key is on Sonarr's Connection tab. Without it the TMDB and poster passes
  are skipped.
- After putting one show into one folder over SSH, run Scan folders and then Check
  files. Merge in the [file manager](file-manager.md) records both itself.
- `media_title_season` is not kept up to date: nothing calls
  `refresh_season_counts`. Do not read it.
- `services/library_compare.py` also decides whether a remote file may be deleted
  (remote space). A change here changes what can be deleted there.

## Where to start

| To change | Read |
|---|---|
| Rows, merging, TMDB claims | `models/media_title.py`: `upsert`, `set_folder`, `_absorb`, `_set_tmdb` |
| The scan and picks | `services/media_titles.py`: `scan_folders`, `match_tmdb`, `clear_match`, `fill_posters`, `pick` |
| TMDB requests, waits | `services/renames/tmdb.py`: `TmdbClient` |
| What the Library list calls a title | `services/media_index.py`: `library_view`, `_merge`, `_judge`, `_reason` |
| One title, episode by episode | `services/media_index.py`: `title_detail`; `services/library_compare.py`: `compare_series`, `compare_movie`, `same_file` |
| Finding a folder here | `services/local_library.py`: `locate`, `Titles.match`, `files_of`, `normalise`; `services/media_index.py`: `folder_here` |
| Edited files in comparisons | `services/edited_ledger.py`: `as_arrived` |
| Title checks and episode titles, used by [renames](renames.md) | `models/title_store.py`: `TitleStore` |
| The screens | `frontend/src/components/media-index/library.tsx`, `frontend/src/components/media-index/needs-you.tsx`, `frontend/src/components/integrations/library-panel.tsx`, `frontend/src/components/integrations/title-dialog.tsx` |

## Proof

`tests/test_media_titles.py`, `tests/test_media_index_lists.py`,
`tests/test_media_library_routes.py`, `tests/test_library_compare.py`,
`tests/test_edited_ledger.py`, `tests/test_autosync_gate.py` (title rows).
