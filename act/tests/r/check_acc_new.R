#!/usr/bin/env Rscript
# Behaviour checks for act/core/acc_new.R with a fake GGIR (no GGIR/optparse needed).
# Usage: Rscript act/tests/r/check_acc_new.R <path/to/acc_new.R> <empty-temp-dir>
# Prints "ALL CHECKS PASSED" and exits 0, or stops with the failed check.

args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 2)
script <- normalizePath(args[1], mustWork = TRUE)
work <- args[2]
dir.create(work, recursive = TRUE, showWarnings = FALSE)
work <- normalizePath(work, mustWork = TRUE)

source(script)  # must not run main()

check <- function(label, ok) {
  if (!isTRUE(ok)) {
    stop("CHECK FAILED: ", label, call. = FALSE)
  }
  cat("ok -", label, "\n")
}

put <- function(root, rel, text = "x\n") {
  path <- file.path(root, rel)
  dir.create(dirname(path), recursive = TRUE, showWarnings = FALSE)
  cat(text, file = path)
  invisible(path)
}

# ---- pure helpers -----------------------------------------------------------
check("loose file has no session context",
      is.null(resolve_session_context("sub-T001/accel/sub-T001_ses-1_accel.csv", "/in")))
ctx <- resolve_session_context("sub-T001/accel/ses-2/sub-T001_ses-2_accel.csv", "/in")
check("session context name", identical(ctx$session_name, "ses-2"))
check("session context rel", identical(ctx$session_rel, "sub-T001/accel/ses-2"))
ext <- resolve_session_context("sub-T006/ses-accel1/beh/sub-T006_ses-accel1_accel.csv", "/in")
check("extend layout session", identical(ext$session_name, "ses-accel1"))
check("a ses- prefix in the file name alone is not a session folder",
      is.null(resolve_session_context("sub-T001/accel/ses-1_accel.csv", "/in")))

files <- c(
  "sub-1/accel/ses-1/sub-1_ses-1_accel.csv",
  "sub-1/accel/sub-1_ses-1_accel.csv",
  "sub-1/accel/._sub-1_ses-1_accel.csv",
  "sub-1/accel/.tmp-1-3-3-to-4/sub-1_ses-3_accel.csv",
  "sub-1/derivatives/ses-1/x.csv",
  "sub-1/accel/ses-2/sub-1_ses-2_accel.csv"
)
reasons <- classify_candidates(files, sizes = c(10, 10, 10, 10, 10, 0))
check("classify reasons", identical(
  reasons,
  c("", "no_session_dir", "appledouble", "tmp_folder", "derivatives", "empty_file")
))
check("classify without sizes keeps 0-byte unknown",
      identical(classify_candidates(files[6]), ""))

orphans <- loose_without_session_folder(
  c("sub-1/accel/sub-1_ses-1_accel.csv", "sub-1/accel/sub-1_ses-9_accel.csv"),
  c("sub-1/accel/ses-1/sub-1_ses-1_accel.csv")
)
check("orphan loose file detected", identical(orphans, "sub-1/accel/sub-1_ses-9_accel.csv"))
check("no loose files -> no orphans", length(loose_without_session_folder(character(0), files)) == 0)

# ---- full run with a fake GGIR ----------------------------------------------
indir <- file.path(work, "act-int-ready")
outdir <- file.path(work, "output")
put(indir, "sub-T001/accel/sub-T001_ses-1_accel.csv")            # loose, has folder twin
put(indir, "sub-T001/accel/ses-1/sub-T001_ses-1_accel.csv")
put(indir, "sub-T001/accel/ses-2/sub-T001_ses-2_accel.csv")
put(indir, "sub-T001/accel/._sub-T001_ses-1_accel.csv")
put(indir, "sub-T001/accel/.tmp-T001-3-3-to-4/sub-T001_ses-3_accel.csv")
put(indir, "sub-T002/accel/sub-T002_ses-4_accel.csv")            # loose, NO folder twin
put(indir, "sub-T002/accel/ses-1/sub-T002_ses-1_accel.csv")
put(indir, "sub-T003/accel/ses-1/sub-T003_ses-1_accel.csv", "")  # 0 bytes
put(indir, "sub-T004/accel/ses-1/sub-T004_ses-1_accel.csv")      # fake GGIR fails here
put(indir, "sub-T005/accel/ses-1/sub-T005_ses-1_accel.csv")      # new, no results yet
put(indir, "notasub-9/accel/ses-1/x_accel.csv")                  # not a sub-* folder
put(indir, "Pre-Actigraphy/sub-1/accel/ses-1/y_accel.csv")       # not a sub-* folder

deriv <- "derivatives/GGIR-3.2.6/"
results_dir <- function(sub, ses) {
  file.path(outdir, deriv, sub, "accel", ses, paste0("output_", ses), paste0("output_", ses), "results")
}
# Existing results for everything except sub-T005 ses-1.
for (pair in list(c("sub-T001", "ses-1"), c("sub-T001", "ses-2"), c("sub-T002", "ses-1"), c("sub-T004", "ses-1"))) {
  put(results_dir(pair[1], pair[2]), "part5_daysummary_MM_L44.8M100.6V428.8_T5A5.csv")
}

calls_file <- file.path(work, "calls.txt")
fake_ggir <- function(datadir, outputdir, studyname, ...) {
  cat(datadir, "\n", file = calls_file, append = TRUE, sep = "")
  if (grepl("sub-T004", datadir, fixed = TRUE)) {
    stop("fake GGIR failure")
  }
  res <- file.path(outputdir, paste0("output_", studyname), "results")
  dir.create(res, recursive = TRUE, showWarnings = FALSE)
  cat("x\n", file = file.path(res, "part5_daysummary_WW_fake.csv"))
  invisible(NULL)
}

Sys.setenv(GGIR_NCORES = "1", GGIR_PREFER_RAW = "TRUE", GGIR_SUBJECTS = "")
log <- capture.output(
  res <- run_study(indir, outdir, deriv, layout = "auto", ggir_fun = fake_ggir)
)
writeLines(log, file.path(work, "run.log"))
has <- function(pattern) any(grepl(pattern, log))

check("run did not stop on loose files", is.data.frame(res))
check("five sessions attempted", nrow(res) == 5)
status_of <- function(rel) res$status[res$file == rel]
check("ses folder files ok", identical(status_of("sub-T001/accel/ses-1/sub-T001_ses-1_accel.csv"), "ok"))
check("failing file reported as failed, others still ran",
      identical(status_of("sub-T004/accel/ses-1/sub-T004_ses-1_accel.csv"), "failed") &&
        sum(res$status == "ok") == 4)
check("loose files never sent to GGIR", !any(grepl("accel/sub-T00[12]_ses", res$file)))
check("0-byte file never sent to GGIR", !any(grepl("sub-T003", res$file)))
check(".tmp folder never sent to GGIR", !any(grepl(".tmp-", res$file, fixed = TRUE)))
check("non sub-* folders ignored", !any(grepl("notasub|Pre-Actigraphy", res$file)))
check("new session processed first",
      identical(res$file[1], "sub-T005/accel/ses-1/sub-T005_ses-1_accel.csv"))
calls <- readLines(calls_file)
check("GGIR called once per session file", length(calls) == 5 && !any(duplicated(calls)))
check("new session output written",
      file.exists(file.path(results_dir("sub-T005", "ses-1"), "part5_daysummary_WW_fake.csv")))

check("warning for loose files", has("WARNING: skipping 2 file\\(s\\) not inside a ses-\\* folder"))
check("warning names loose path", has("WARNING:   sub-T001/accel/sub-T001_ses-1_accel.csv"))
check("warning for loose file with no folder twin",
      has("WARNING: skipping 1 file\\(s\\) that have NO matching ses-\\* folder"))
check("warning for 0-byte file", has("WARNING: skipping 1 file\\(s\\) that are 0 bytes"))
check("stranded .tmp-* session reported by path",
      has("WARNING: skipping 1 file\\(s\\) in a .tmp-\\* folder") &&
        has("WARNING:   sub-T001/accel/.tmp-T001-3-3-to-4/sub-T001_ses-3_accel.csv"))
check("macOS ._ file reported", has("WARNING: skipping 1 file\\(s\\) that are macOS ._ files"))
check("skipped files counted", has("^files skipped before processing: 5$"))
check("summary printed", has("==== GGIR run summary ====") && has("^ok: 4$") && has("^failed: 1$"))
check("failed file listed with reason", has("sub-T004/accel/ses-1/sub-T004_ses-1_accel.csv : fake GGIR failure"))

# ---- subject filter and empty input -----------------------------------------
Sys.setenv(GGIR_SUBJECTS = "T002")
unlink(calls_file)
invisible(capture.output(res2 <- run_study(indir, outdir, deriv, ggir_fun = fake_ggir)))
check("subject filter limits the run",
      nrow(res2) == 1 && identical(res2$file, "sub-T002/accel/ses-1/sub-T002_ses-1_accel.csv"))

Sys.setenv(GGIR_SUBJECTS = "")
empty_in <- file.path(work, "empty-in")
dir.create(empty_in)
invisible(capture.output(res3 <- run_study(empty_in, file.path(work, "empty-out"), deriv, ggir_fun = fake_ggir)))
check("empty input root is not an error", is.data.frame(res3) && nrow(res3) == 0)

# ---- two workers: a failing file does not lose the others --------------------
Sys.setenv(GGIR_NCORES = "2")
invisible(capture.output(res4 <- run_study(indir, outdir, deriv, ggir_fun = fake_ggir)))
check("parallel run keeps per-file results",
      nrow(res4) == 5 && sum(res4$status == "ok") == 4 && sum(res4$status == "failed") == 1)

# ---- a worker that dies takes only its own file with it (mc.preschedule) -----
dying_ggir <- function(datadir, ...) {
  if (grepl("sub-T004", datadir, fixed = TRUE)) tools::pskill(Sys.getpid(), tools::SIGKILL)
  invisible(NULL)
}
invisible(capture.output(
  res5 <- suppressWarnings(run_study(indir, outdir, deriv, ggir_fun = dying_ggir))
))
check("killed worker loses only its own file",
      nrow(res5) == 5 && sum(res5$status == "ok") == 4 &&
        identical(res5$file[res5$status == "failed"], "sub-T004/accel/ses-1/sub-T004_ses-1_accel.csv"))

# ---- the installed.packages() cache is complete before any worker starts -----
# Workers share tempdir(); if each fills the cache itself, one can read a
# half-written file. A worker must find it there and leave it unchanged.
cache_state <- function() {
  file.info(list.files(tempdir(), "^libloc_.*[.]rds$", full.names = TRUE))[c("size", "mtime")]
}
cache_ggir <- function(datadir, ...) {
  before <- cache_state()
  utils::installed.packages()
  if (nrow(before) == 0 || !identical(before, cache_state())) stop("package cache not ready")
  invisible(NULL)
}
unlink(list.files(tempdir(), "^libloc_", full.names = TRUE))
invisible(capture.output(res6 <- run_study(indir, outdir, deriv, ggir_fun = cache_ggir)))
check("package cache is filled before workers start", nrow(res6) == 5 && all(res6$status == "ok"))

cat("ALL CHECKS PASSED\n")
