#!/usr/bin/env Rscript
# Run the real main() of acc_new.R with stand-ins for GGIR and optparse, so the
# exit status can be tested without either package.
# Usage: Rscript run_main_fake_ggir.R <acc_new.R> <input_dir> <output_dir>
# The fake GGIR fails for files whose path contains "FAIL".
args <- commandArgs(trailingOnly = TRUE)

library <- function(...) invisible(NULL)
make_option <- function(...) NULL
OptionParser <- function(...) NULL
parse_args <- function(...) {
  list(input_dir = args[2], output_dir = args[3], deriv_dir = "derivatives/GGIR-3.2.6/",
       layout = "boost", sleep_log = "")
}
GGIR <- function(datadir, ...) {
  if (grepl("FAIL", datadir, fixed = TRUE)) stop("fake GGIR failure")
  invisible(NULL)
}

source(args[1])
main()
cat("MAIN RETURNED\n")
