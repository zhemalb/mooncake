args <- commandArgs(trailingOnly = TRUE)
if (length(args) != 2L) {
    stop("Usage: Rscript --vanilla plot.R measurements.jsonl threshold.png")
}

read_pairs <- function(path) {
    connection <- file(path, open = "rt", encoding = "UTF-8")
    on.exit(close(connection))
    rows <- jsonlite::stream_in(connection, verbose = FALSE)
    keys <- c("rate_mib_s", "repeat")
    columns <- c(keys, "elapsed_ms", "ideal_ms")
    if (!all(c("mode", "scenario", columns) %in% names(rows)) ||
        nrow(rows) == 0L || anyNA(rows[c("mode", "scenario", columns)]) ||
        !all(rows$scenario == "ram") ||
        !all(rows$mode %in% c("remote", "recompute")) ||
        anyDuplicated(rows[c("mode", keys)])) {
        stop("Expected one cold-RAM transfer and one recompute row for each pair")
    }

    remote <- rows[rows$mode == "remote", columns]
    recompute <- rows[rows$mode == "recompute", columns]
    pairs <- merge(remote, recompute, by = keys, all = TRUE,
                   suffixes = c("_remote", "_recompute"))
    if (anyNA(pairs) || !all(is.finite(as.matrix(pairs))) ||
        any(pairs$rate_mib_s <= 0) || any(pairs$ideal_ms_recompute <= 0)) {
        stop("Missing pair, non-finite timing or non-positive rate or budget")
    }

    pairs$delta <- pairs$elapsed_ms_remote - pairs$elapsed_ms_recompute
    pairs
}

format_rate <- function(x) format(x, trim = TRUE, decimal.mark = ",")

draw_plot <- function(pairs, path) {
    rates <- sort(unique(pairs$rate_mib_s))
    groups <- split(pairs$delta, factor(pairs$rate_mib_s, levels = rates))
    observations <- vapply(groups, length, integer(1))
    if (length(rates) < 2L || length(unique(observations)) != 1L) {
        stop("Expected at least two rates with an equal number of complete pairs")
    }

    numerator <- pairs$ideal_ms_remote * pairs$rate_mib_s
    recompute_budget <- pairs$ideal_ms_recompute
    if (diff(range(numerator)) > 1e-6 || diff(range(recompute_budget)) > 1e-6) {
        stop("Expected fixed payload size and recompute budget")
    }
    ideal <- function(rate) median(numerator) / rate - median(recompute_budget)
    estimated_threshold <- median(numerator) / median(recompute_budget)
    theory_left <- min(rates[1], estimated_threshold * 0.965)
    theory_rates <- seq(theory_left, max(rates), length.out = 250)
    xlim <- c(theory_left - 0.25, max(rates) + 0.42)
    limits <- range(0, pairs$delta, ideal(theory_rates))
    padding <- 0.12 * diff(limits)
    ylim <- limits + c(-padding, padding)

    delta_min <- vapply(groups, min, numeric(1))
    delta_max <- vapply(groups, max, numeric(1))
    delta_median <- vapply(groups, median, numeric(1))
    signs <- ifelse(delta_min > 0, 1, ifelse(delta_max < 0, -1, 0))
    transitions <- which(head(signs, -1) * tail(signs, -1) == -1)
    if (length(transitions) > 0L) {
        nearest <- transitions[which.min(diff(rates)[transitions])]
        bracket <- rates[c(nearest, nearest + 1L)]
    } else {
        bracket <- NULL
    }

    measured <- "#174E75"
    dots <- grDevices::adjustcolor(measured, alpha.f = 0.72)
    theory <- "#6C4E39"
    ink <- "#172838"
    quiet <- "#415568"
    grid <- "#DAE3EB"
    baseline <- "#526777"

    device <- if (capabilities("cairo")) "cairo" else getOption("bitmapType")
    grDevices::png(path, width = 1680, height = 1080, res = 150,
                   type = device, bg = "white")
    on.exit(grDevices::dev.off())
    par(family = "sans", mar = c(7.5, 6, 5.2, 1.3), mgp = c(2.8, 0.75, 0),
        tcl = -0.29, las = 1, xaxs = "i", yaxs = "i", col.axis = ink)
    plot.new()
    plot.window(xlim, ylim)
    rect(xlim[1], ylim[1], xlim[2], 0, col = "#F2F7FC", border = NA)
    rect(xlim[1], 0, xlim[2], ylim[2], col = "#FAF6F1", border = NA)
    if (!is.null(bracket)) {
        rect(bracket[1], ylim[1], bracket[2], ylim[2],
             col = grDevices::adjustcolor("#B48B39", alpha.f = 0.14), border = NA)
        text(mean(bracket), ylim[2] - diff(ylim) * 0.029, "Смена победителя",
             col = theory, cex = 0.87)
    }
    ticks <- pretty(ylim, n = 7)
    ticks <- ticks[ticks >= ylim[1] & ticks <= ylim[2]]
    abline(h = ticks[ticks != 0], v = rates, col = grid, lwd = 0.8)
    abline(h = 0, col = baseline, lwd = 1.3)
    lines(theory_rates, ideal(theory_rates), col = theory, lty = 2, lwd = 2.1)

    spread <- 0.08 * min(diff(rates))
    segments(rates, delta_min, rates, delta_max, col = measured, lwd = 2.3)
    segments(rates - spread * 0.55, delta_min, rates + spread * 0.55, delta_min,
             col = measured, lwd = 1.6)
    segments(rates - spread * 0.55, delta_max, rates + spread * 0.55, delta_max,
             col = measured, lwd = 1.6)
    for (i in seq_along(rates)) {
        offsets <- if (observations[i] > 1L) {
            seq(-spread, spread, length.out = observations[i])
        } else 0
        points(rates[i] + offsets, groups[[i]], col = dots, pch = 16, cex = 0.75)
    }
    points(rates, delta_median, col = measured, bg = "white", pch = 23,
           lwd = 2.1, cex = 1.45)

    points(estimated_threshold, 0, pch = 21, bg = "white", col = theory,
           lwd = 1.6, cex = 0.85)
    text(theory_left + 0.06, diff(ylim) * 0.051,
         paste(format_rate(round(estimated_threshold, 1)), "по расчёту"),
         adj = 0, col = theory, cex = 0.94)
    text(xlim[2] - 0.17, diff(ylim) * 0.052, "Быстрее пересчёт",
         adj = 1, col = quiet, cex = 0.96)
    text(xlim[2] - 0.17, -diff(ylim) * 0.052, "Быстрее получение",
         adj = 1, col = quiet, cex = 0.96)

    axis(1, at = rates, labels = format_rate(rates), col = baseline, cex.axis = 1.02)
    axis(2, at = ticks, labels = format_rate(ticks), col = baseline, cex.axis = 1.02)
    box(col = baseline, lwd = 0.85)
    mtext("Ограничение скорости в прокси, МиБ/с", side = 1, line = 2.3,
          col = ink, cex = 1.1)
    mtext("Получение минус пересчёт, мс", side = 2, line = 3.65, las = 0,
          col = ink, cex = 1.1)
    mtext("Когда выгоднее скачать префикс?", side = 3, line = 3.15,
          adj = 0, font = 2, col = ink, cex = 1.68)
    subtitle <- sprintf(
        "Холодное чтение из RAM и модельный пересчёт  ·  %s МиБ  ·  %d пар на скорость",
        format_rate(median(numerator) / 1000), observations[1])
    mtext(subtitle, side = 3, line = 1.2, adj = 0, col = quiet, cex = 0.98)

    legend(xlim[1], ylim[1] - diff(ylim) * 0.18,
           legend = c("Отдельные повторы", "Медиана и диапазон",
                      "Расчёт без накладных расходов"),
           col = c(dots, measured, theory), pch = c(16, 23, NA),
           pt.bg = c(NA, "white", NA), lty = c(0, 0, 2),
           lwd = c(1, 1.7, 2.1), text.col = ink, xpd = NA,
           horiz = TRUE, bty = "n", x.intersp = 0.7, cex = 0.98,
           seg.len = 2.4)
    mtext("Точки каждой скорости слегка разнесены по горизонтали.",
          side = 1, line = 6.1, adj = 0, col = quiet, cex = 0.82)
}

draw_plot(read_pairs(args[1]), args[2])
