#!/usr/bin/env Rscript

# Usage: Rscript act/core/acc_new.R --input_dir <bids-root> --output_dir <out-root> --deriv_dir derivatives/GGIR-3.2.6/
#
# Environment variables:
#   GGIR_SUBJECTS       comma-separated subject ids (without "sub-"); default all
#   GGIR_NCORES         parallel workers (default 3)
#   GGIR_OVERWRITE      GGIR overwrite flag (default TRUE)
#   GGIR_PREFER_RAW     TRUE = prefer *_accel.csv over .gt3x in a session folder
#   GGIR_LAYOUT         auto | boost | extend
#   GGIR_SLEEP_LOG      explicit sleep log path
#   GGIR_USE_SLEEP_LOG  TRUE/FALSE
#   GGIR_WARN_LIST_MAX  how many skipped paths to print per reason (default 25)
#
# Files that cannot be processed are skipped with a WARNING and never stop the
# run: files with no ses-* folder in their path (for example the old flat layout
# sub-X/accel/sub-X_ses-N_accel.csv), macOS "._" files, anything under a hidden
# folder, anything under a "derivatives" folder, and 0-byte files. Data files in
# a .tmp-* folder (left behind when a session renumbering was interrupted) are
# always listed in full, because that session may exist nowhere else.
# Sessions with no GGIR results yet are processed first. Each file runs in its
# own worker, so one failing file does not take others with it. A summary is
# printed at the end. Exit status is 1 only when nothing at all succeeded.

resolve_session_context <- function(relative_file, input_dir) {
  parts <- strsplit(relative_file, "/", fixed = TRUE)[[1]]
  dir_parts <- parts[-length(parts)]
  ses_idx <- which(grepl("^ses-", dir_parts))
  if (length(ses_idx) == 0) {
    return(NULL)
  }
  ses_i <- ses_idx[length(ses_idx)]
  session_name <- parts[ses_i]
  session_rel <- paste(parts[seq_len(ses_i)], collapse = "/")
  list(
    session_name = session_name,
    session_rel = session_rel,
    datafile = file.path(input_dir, relative_file)
  )
}

# Why a candidate file is skipped; "" means keep. `sizes` is optional (bytes).
classify_candidates <- function(relative_files, sizes = NULL) {
  reason <- character(length(relative_files))
  for (i in seq_along(relative_files)) {
    parts <- strsplit(relative_files[i], "/", fixed = TRUE)[[1]]
    base <- parts[length(parts)]
    dir_parts <- parts[-length(parts)]
    if (startsWith(base, "._")) {
      reason[i] <- "appledouble"
    } else if (any(startsWith(dir_parts, ".tmp-"))) {
      reason[i] <- "tmp_folder"
    } else if (startsWith(base, ".") || any(startsWith(dir_parts, "."))) {
      reason[i] <- "hidden"
    } else if (any(dir_parts == "derivatives")) {
      reason[i] <- "derivatives"
    } else if (!any(grepl("^ses-", dir_parts))) {
      reason[i] <- "no_session_dir"
    } else if (!is.null(sizes) && !is.na(sizes[i]) && sizes[i] == 0) {
      reason[i] <- "empty_file"
    }
  }
  reason
}

# Loose files named sub-X_ses-N_accel.* whose ses-N folder (next to them) holds
# no usable file. Those sessions are NOT processed, so they are listed in full.
loose_without_session_folder <- function(loose_files, kept_files) {
  if (length(loose_files) == 0) {
    return(character(0))
  }
  kept_dirs <- unique(dirname(kept_files))
  orphan <- logical(length(loose_files))
  for (i in seq_along(loose_files)) {
    base <- basename(loose_files[i])
    m <- regmatches(base, regexpr("ses-[A-Za-z0-9]+", base))
    if (length(m) == 0) {
      next
    }
    orphan[i] <- !(file.path(dirname(loose_files[i]), m[1]) %in% kept_dirs)
  }
  loose_files[orphan]
}

report_skipped <- function(paths, why, list_max = 25) {
  if (length(paths) == 0) {
    return(invisible(NULL))
  }
  cat(sprintf("WARNING: skipping %d file(s) %s\n", length(paths), why))
  shown <- utils::head(paths, list_max)
  for (path in shown) {
    cat("WARNING:   ", path, "\n", sep = "")
  }
  if (length(paths) > length(shown)) {
    cat(sprintf("WARNING:   ... and %d more\n", length(paths) - length(shown)))
  }
  invisible(NULL)
}

# GGIR writes <outputdir>/output_<studyname>/results/part5_daysummary_*.csv.
session_has_results <- function(outputdir, studyname) {
  results_dir <- file.path(outputdir, paste0("output_", studyname), "results")
  if (!dir.exists(results_dir)) {
    return(FALSE)
  }
  length(list.files(results_dir, pattern = "^part5_daysummary.*\\.csv$")) > 0
}

resolve_sleep_log <- function(input_dir, layout = "auto") {
  candidates <- c(
    file.path(input_dir, "sleep_log_extend.csv"),
    file.path(input_dir, "sourcedata", "sleep_logs", "sleep_log_extend.csv"),
    file.path(input_dir, "sleep_log_intervention.csv"),
    file.path(input_dir, "sleep_log_observational.csv")
  )
  for (candidate in candidates) {
    if (file.exists(candidate)) {
      return(normalizePath(candidate, winslash = "/", mustWork = FALSE))
    }
  }

  last_folder <- basename(normalizePath(input_dir, winslash = "/", mustWork = FALSE))
  if (layout == "extend" || grepl("BikeExtend", input_dir, fixed = TRUE)) {
    return(normalizePath(file.path(input_dir, "sleep_log_extend.csv"), winslash = "/", mustWork = FALSE))
  }
  if (grepl("act-obs", last_folder, fixed = TRUE)) {
    return(normalizePath(file.path(input_dir, "sleep_log_observational.csv"), winslash = "/", mustWork = FALSE))
  }
  normalizePath(file.path(input_dir, "sleep_log_intervention.csv"), winslash = "/", mustWork = FALSE)
}

detect_layout <- function(relative_files, input_dir) {
  if (any(grepl("ses-accel", relative_files, fixed = TRUE))) {
    return("extend")
  }
  if (any(grepl("/accel/ses-", relative_files, fixed = TRUE))) {
    return("boost")
  }
  if (grepl("BikeExtend", input_dir, fixed = TRUE)) {
    return("extend")
  }
  "boost"
}

# Runs one study root. Returns a data.frame(file, status, error).
# `ggir_fun` is only passed by tests; production uses GGIR::GGIR.
run_study <- function(InputDir, OutputDir, ProjectDerivDir = "derivatives/GGIR-3.2.6/",
                      layout = "auto", sleep_log = "", ggir_fun = NULL) {
  if (is.null(ggir_fun)) {
    ggir_fun <- get("GGIR", mode = "function")
  }
  InputDirAbs <- normalizePath(InputDir, winslash = "/", mustWork = FALSE)
  OutputDirAbs <- normalizePath(OutputDir, winslash = "/", mustWork = FALSE)

  directories <- list.dirs(InputDirAbs, recursive = FALSE, full.names = TRUE)
  subdirs <- directories[grepl("^sub-", basename(directories))]

  subjects_env <- Sys.getenv("GGIR_SUBJECTS", "")
  if (nzchar(subjects_env)) {
    wanted <- trimws(unlist(strsplit(subjects_env, ",", fixed = TRUE)))
    wanted <- wanted[nzchar(wanted)]
    if (length(wanted) > 0) {
      keep <- basename(subdirs) %in% paste0("sub-", wanted)
      subdirs <- subdirs[keep]
      print(paste("GGIR_SUBJECTS filter:", paste(wanted, collapse = ",")))
    }
  }
  print(paste("subdirs found: ", length(subdirs)))

  FinalDerivPath <- file.path(OutputDirAbs, ProjectDerivDir)
  if (!dir.exists(FinalDerivPath)) {
    dir.create(FinalDerivPath, recursive = TRUE)
  }

  all_candidates <- character(0)
  if (length(subdirs) > 0) {
    all_candidates <- list.files(
      subdirs,
      pattern = "\\.(gt3x|csv)$",
      recursive = TRUE,
      include.dirs = FALSE,
      all.files = TRUE,  # also see ._ files and .tmp-* folders, to report them
      full.names = TRUE,
      no.. = TRUE
    )
  }
  print(paste("Files found: ", length(all_candidates)))

  GGIRfilesAbs <- normalizePath(all_candidates, winslash = "/", mustWork = FALSE)
  RelativeFiles <- ifelse(
    startsWith(GGIRfilesAbs, paste0(InputDirAbs, "/")),
    substring(GGIRfilesAbs, nchar(InputDirAbs) + 2),
    GGIRfilesAbs
  )
  # ifelse() on an empty input returns logical(0); keep it a character vector.
  RelativeFiles <- as.character(RelativeFiles)

  list_max <- suppressWarnings(as.integer(Sys.getenv("GGIR_WARN_LIST_MAX", "25")))
  if (is.na(list_max) || list_max < 0) list_max <- 25L
  skip_reason <- classify_candidates(RelativeFiles, sizes = file.size(GGIRfilesAbs))
  kept <- RelativeFiles[skip_reason == ""]
  loose <- RelativeFiles[skip_reason == "no_session_dir"]
  report_skipped(loose, "not inside a ses-* folder (not processed):", list_max)
  report_skipped(
    loose_without_session_folder(loose, kept),
    "that have NO matching ses-* folder with data, so that session is missing from this run:",
    .Machine$integer.max
  )
  report_skipped(RelativeFiles[skip_reason == "empty_file"], "that are 0 bytes:", .Machine$integer.max)
  report_skipped(RelativeFiles[skip_reason == "appledouble"], "that are macOS ._ files:", list_max)
  report_skipped(
    RelativeFiles[skip_reason == "tmp_folder"],
    "in a .tmp-* folder left by an interrupted renumbering (possible stranded session, not processed):",
    .Machine$integer.max
  )
  report_skipped(RelativeFiles[skip_reason == "hidden"], "that are hidden or in a hidden folder:", list_max)
  report_skipped(RelativeFiles[skip_reason == "derivatives"], "under a derivatives folder:", list_max)
  n_skipped <- sum(skip_reason != "")
  RelativeFiles <- kept

  if (identical(layout, "auto")) {
    layout <- detect_layout(RelativeFiles, InputDirAbs)
  }
  print(paste("Layout:", layout))

  prefer_raw <- isTRUE(as.logical(Sys.getenv("GGIR_PREFER_RAW", "FALSE")))
  candidate_groups <- split(RelativeFiles, dirname(RelativeFiles))
  GGIRfiles <- unlist(lapply(candidate_groups, function(paths) {
    gt3x <- paths[grepl("\\.gt3x$", paths, ignore.case = TRUE)]
    csv <- paths[grepl("_accel\\.csv$", paths, ignore.case = TRUE)]
    if (layout == "extend" && length(csv) == 0) {
      csv <- paths[grepl("\\.csv$", paths, ignore.case = TRUE)]
    }

    if (prefer_raw) {
      if (length(csv) > 0) return(csv[1])
      if (length(gt3x) > 0) return(gt3x[1])
    } else {
      if (length(gt3x) > 0) return(gt3x[1])
      if (length(csv) > 0) return(csv[1])
    }

    character(0)
  }), use.names = FALSE)
  if (is.null(GGIRfiles)) {
    GGIRfiles <- character(0)
  }

  SleepLog <- sleep_log
  if (is.null(SleepLog) || !nzchar(SleepLog)) {
    SleepLog <- resolve_sleep_log(InputDirAbs, layout = layout)
  } else {
    SleepLog <- normalizePath(SleepLog, winslash = "/", mustWork = FALSE)
  }

  use_sleep_log <- isTRUE(as.logical(Sys.getenv("GGIR_USE_SLEEP_LOG", "FALSE")))
  if (layout == "extend") {
    use_sleep_log <- isTRUE(as.logical(Sys.getenv("GGIR_USE_SLEEP_LOG", "TRUE")))
  }
  if (file.exists(SleepLog)) {
    use_sleep_log <- TRUE
  }

  print(paste("Input Directory:", InputDirAbs))
  print(paste("Output Directory:", OutputDirAbs))
  print(paste("Derivatives Directory:", ProjectDerivDir))
  print(paste("Sleep Log Location:", SleepLog))
  print(paste("Use Sleep Log:", use_sleep_log))

  session_output_dir <- function(session_rel, session_name) {
    file.path(OutputDirAbs, ProjectDerivDir, session_rel, paste0("output_", session_name))
  }

  # Sessions with no results yet go first, so new data is not stuck behind a
  # full re-run of everything else.
  has_results <- vapply(GGIRfiles, function(relative_file) {
    ctx <- resolve_session_context(relative_file, InputDirAbs)
    if (is.null(ctx)) {
      return(FALSE)
    }
    session_has_results(session_output_dir(ctx$session_rel, ctx$session_name), ctx$session_name)
  }, logical(1), USE.NAMES = FALSE)
  GGIRfiles <- GGIRfiles[order(has_results)]
  print(paste("Sessions to process: ", length(GGIRfiles)))
  print(paste("Sessions with no results yet (processed first): ", sum(!has_results)))

  process_one <- function(r) {
    tryCatch({
      ctx <- resolve_session_context(r, InputDirAbs)
      if (is.null(ctx)) {
        print(paste("WARNING: skipping (no ses-* folder in path):", r))
        return(list(file = r, status = "skipped", error = "no ses-* folder in path"))
      }
      datafile <- ctx$datafile
      studyname <- ctx$session_name
      outputdir <- session_output_dir(ctx$session_rel, ctx$session_name)

      print(paste("Processing: ", r))
      print(paste("datafile: ", datafile))
      print(paste("outputdir: ", outputdir))
      print(paste("studyname: ", studyname))

      if (!file.exists(datafile)) {
        print(paste("Error: datafile does not exist ->", datafile))
        return(list(file = r, status = "missing", error = "datafile does not exist"))
      }
      if (!dir.exists(outputdir)) {
        dir.create(outputdir, recursive = TRUE)
      }

      ggir_args <- list(
        mode = 1:6,
        datadir = datafile,
        outputdir = outputdir,
        studyname = studyname,
        overwrite = isTRUE(as.logical(Sys.getenv("GGIR_OVERWRITE", "TRUE"))),
        desiredtz = "America/Chicago",
        print.filename = TRUE,
        idloc = 6,
        do.report = c(2, 4, 5, 6),
        epochvalues2csv = TRUE,
        acc.metric = "ENMO",
        windowsizes = c(5, 900, 3600),
        ignorenonwear = TRUE,
        timewindow = c("WW", "MM", "OO"),
        hrs.del.start = 4,
        hrs.del.end = 3,
        maxdur = 9,
        threshold.lig = 44.8,
        threshold.mod = 100.6,
        threshold.vig = 428.8,
        part6CR = TRUE,
        visualreport = TRUE,
        old_visualreport = FALSE
      )

      if (use_sleep_log && file.exists(SleepLog)) {
        ggir_args$loglocation <- SleepLog
        ggir_args$colid <- 1
        ggir_args$coln1 <- 2
        ggir_args$sleepwindowType <- "TimeInBed"
        ggir_args$imputeTimegaps <- TRUE
      }

      do.call(ggir_fun, ggir_args)
      list(file = r, status = "ok", error = "")
    }, error = function(e) {
      msg <- conditionMessage(e)
      print(paste("FAILED:", r, "->", msg))
      list(file = r, status = "failed", error = msg)
    })
  }

  ncores <- as.integer(Sys.getenv("GGIR_NCORES", "3"))
  if (is.na(ncores) || ncores < 1) ncores <- 1L
  raw_results <- list()
  if (length(GGIRfiles) > 0) {
    # mc.preschedule = FALSE: one worker per file, started in list order. A
    # worker that dies (for example out of memory) only loses its own file.
    # GGIR calls installed.packages(), which keeps a cache file in the temp
    # folder all workers share. Fill it first: otherwise one worker can read it
    # while another is still writing it ("error reading from connection").
    invisible(utils::installed.packages())
    raw_results <- parallel::mclapply(
      GGIRfiles, process_one,
      mc.cores = ncores, mc.preschedule = FALSE
    )
  }

  status <- character(length(GGIRfiles))
  error <- character(length(GGIRfiles))
  for (i in seq_along(GGIRfiles)) {
    res <- if (i <= length(raw_results)) raw_results[[i]] else NULL
    if (is.list(res) && !is.null(res$status)) {
      status[i] <- as.character(res$status)
      error[i] <- as.character(res$error)
    } else {
      status[i] <- "failed"
      error[i] <- if (inherits(res, "try-error")) trimws(as.character(res)[1]) else "worker returned no result"
    }
  }

  cat("\n==== GGIR run summary ====\n")
  cat(sprintf("input: %s\n", InputDirAbs))
  cat(sprintf("files skipped before processing: %d\n", n_skipped))
  for (st in c("ok", "failed", "missing", "skipped")) {
    cat(sprintf("%s: %d\n", st, sum(status == st)))
  }
  if (any(status == "failed")) {
    cat("Failed files:\n")
    for (i in which(status == "failed")) {
      cat(sprintf("  %s : %s\n", GGIRfiles[i], error[i]))
    }
  }
  cat("==== end GGIR run summary ====\n")

  invisible(data.frame(file = GGIRfiles, status = status, error = error, stringsAsFactors = FALSE))
}

main <- function() {
  suppressPackageStartupMessages(library(optparse))
  suppressPackageStartupMessages(library(GGIR))

  option_list <- list(
    make_option(c("-p", "--project_dir"), type = "character",
                default = NULL,
                help = "Legacy: Path to the project directory containing sub-* folders", metavar = "character"),
    make_option(c("-i", "--input_dir"), type = "character",
                default = NULL,
                help = "Path to the input directory containing sub-* folders", metavar = "character"),
    make_option(c("-o", "--output_dir"), type = "character",
                default = NULL,
                help = "Path to the output directory where derivatives will be saved", metavar = "character"),
    make_option(c("-d", "--deriv_dir"), type = "character",
                default = "derivatives/GGIR-3.2.6/",
                help = "Path to the derivatives directory relative to output_dir", metavar = "character"),
    make_option(c("-l", "--layout"), type = "character",
                default = Sys.getenv("GGIR_LAYOUT", "auto"),
                help = "Input layout: auto, boost, or extend", metavar = "character"),
    make_option(c("-s", "--sleep_log"), type = "character",
                default = Sys.getenv("GGIR_SLEEP_LOG", ""),
                help = "Optional explicit sleep log CSV path", metavar = "character")
  )

  opt_parser <- OptionParser(option_list = option_list)
  opt <- parse_args(opt_parser)

  InputDir <- opt$input_dir
  if (is.null(InputDir)) {
    InputDir <- opt$project_dir
  }
  if (is.null(InputDir)) {
    InputDir <- "/mnt/nfs/lss/vosslabhpc/Projects/BOOST/InterventionStudy/3-Experiment/data/act-int-test/"
  }

  OutputDir <- opt$output_dir
  if (is.null(OutputDir)) {
    OutputDir <- InputDir
  }

  results <- run_study(
    InputDir = InputDir,
    OutputDir = OutputDir,
    ProjectDerivDir = opt$deriv_dir,
    layout = opt$layout,
    sleep_log = opt$sleep_log
  )

  # Per-file failures are reported above and do not fail the run (QC still
  # runs on what succeeded). Only a run where nothing succeeded exits 1.
  if (nrow(results) > 0 && !any(results$status == "ok")) {
    quit(save = "no", status = 1)
  }
}

# Run only when executed with Rscript, not when source()d by the tests.
if (!interactive() && sys.nframe() == 0L) {
  main()
}
