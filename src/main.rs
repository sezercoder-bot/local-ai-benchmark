//! Rank comparable bench.py JSONL rows, compute Pareto frontiers, and run CI regression gates.
mod html;

use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{self, BufRead};
use std::process::ExitCode;

#[derive(Debug, Clone)]
pub(crate) struct CategoryStat {
    pub(crate) passed: u64,
    pub(crate) total: u64,
    pub(crate) median_s: Option<f64>,
}

#[derive(Debug, Clone)]
pub(crate) struct Run {
    pub(crate) model: String,
    pub(crate) passed: u64,
    pub(crate) total: u64,
    pub(crate) latency: f64,
    pub(crate) p50_s: Option<f64>,
    pub(crate) p95_s: Option<f64>,
    pub(crate) p99_s: Option<f64>,
    pub(crate) ttft_s: Option<f64>,
    pub(crate) speed: Option<f64>,
    pub(crate) vram: Option<u64>,
    pub(crate) non_vram: Option<u64>,
    pub(crate) peak_rss_mib: Option<u64>,
    pub(crate) categories: BTreeMap<String, CategoryStat>,
}

impl Run {
    fn accuracy(&self) -> f64 {
        self.passed as f64 / self.total as f64
    }

    fn effective_score(&self, category: Option<&str>) -> Option<(u64, u64, f64)> {
        if let Some(cat) = category {
            let s = self.categories.get(cat)?;
            Some((s.passed, s.total, s.median_s.unwrap_or(self.latency)))
        } else {
            Some((self.passed, self.total, self.latency))
        }
    }
}

fn opt_nonneg_f64(value: &Value) -> Option<Option<f64>> {
    match value {
        Value::Null => Some(None),
        x => Some(Some(x.as_f64().filter(|n| n.is_finite() && *n >= 0.0)?)),
    }
}

fn opt_u64(value: &Value) -> Option<Option<u64>> {
    match value {
        Value::Null => Some(None),
        x => Some(Some(x.as_u64()?)),
    }
}

fn parse_categories(value: &Value) -> Option<BTreeMap<String, CategoryStat>> {
    let mut out = BTreeMap::new();
    match value {
        Value::Null => return Some(out),
        Value::Object(map) => {
            for (name, entry) in map {
                let passed = entry["passed"].as_u64()?;
                let total = entry["total"].as_u64()?;
                if total == 0 || passed > total {
                    return None;
                }
                let median_s = opt_nonneg_f64(&entry["median_s"])?;
                out.insert(
                    name.clone(),
                    CategoryStat {
                        passed,
                        total,
                        median_s,
                    },
                );
            }
        }
        _ => return None,
    }
    Some(out)
}

fn parse_value(row: &Value) -> Option<Run> {
    let model = row["model"].as_str()?;
    let passed = row["passed"].as_u64()?;
    let total = row["total"].as_u64()?;
    let latency = row["median_s"].as_f64()?;
    if model.trim().is_empty()
        || model.chars().any(char::is_control)
        || total == 0
        || passed > total
        || !latency.is_finite()
        || latency < 0.0
    {
        return None;
    }
    let speed = opt_nonneg_f64(&row["tokens_per_s"])?;
    let p50_s = opt_nonneg_f64(&row["p50_s"])?;
    let p95_s = opt_nonneg_f64(&row["p95_s"])?;
    let p99_s = opt_nonneg_f64(&row["p99_s"])?;
    let ttft_s = opt_nonneg_f64(&row["ttft_s"])?;
    let vram = opt_u64(&row["vram_mib"])?;
    let non_vram = opt_u64(&row["non_vram_mib"])?;
    let peak_rss_mib = opt_u64(&row["peak_rss_mib"])?;
    let categories = parse_categories(&row["categories"])?;
    Some(Run {
        model: model.to_string(),
        passed,
        total,
        latency,
        p50_s,
        p95_s,
        p99_s,
        ttft_s,
        speed,
        vram,
        non_vram,
        peak_rss_mib,
        categories,
    })
}

fn parse(s: &str) -> Option<Run> {
    let row: Value = serde_json::from_str(s).ok()?;
    parse_value(&row)
}

fn rank(reader: impl BufRead) -> Result<Vec<Run>, String> {
    let mut rows = Vec::new();
    let mut buf = String::new();
    reader
        .lines()
        .enumerate()
        .try_for_each(|(i, line)| -> Result<(), String> {
            let s = line.map_err(|e| e.to_string())?;
            if s.trim().is_empty() {
                return Ok(());
            }
            buf.push_str(&s);
            buf.push('\n');
            let _ = i;
            Ok(())
        })?;
    let trimmed = buf.trim();
    if trimmed.is_empty() {
        return Err("No benchmark rows".into());
    }

    if trimmed.starts_with('{') {
        if let Ok(doc) = serde_json::from_str::<Value>(trimmed) {
            if let Some(arr) = doc.get("results").and_then(Value::as_array) {
                for (i, item) in arr.iter().enumerate() {
                    let run = parse_value(item)
                        .ok_or_else(|| format!("Invalid score at index {}", i + 1))?;
                    rows.push(run);
                }
            } else {
                let run = parse_value(&doc).ok_or_else(|| "Invalid score at line 1".to_string())?;
                rows.push(run);
            }
        } else {
            for (i, line) in buf.lines().enumerate() {
                if line.trim().is_empty() {
                    continue;
                }
                let run = parse(line).ok_or_else(|| format!("Invalid score at line {}", i + 1))?;
                rows.push(run);
            }
        }
    } else {
        for (i, line) in buf.lines().enumerate() {
            if line.trim().is_empty() {
                continue;
            }
            let run = parse(line).ok_or_else(|| format!("Invalid score at line {}", i + 1))?;
            rows.push(run);
        }
    }

    if rows.is_empty() {
        return Err("No benchmark rows".into());
    }
    rows.sort_by(|a, b| {
        let left = a.passed as u128 * b.total as u128;
        let right = b.passed as u128 * a.total as u128;
        right
            .cmp(&left)
            .then(a.latency.total_cmp(&b.latency))
            .then(a.model.cmp(&b.model))
    });
    Ok(rows)
}

#[derive(Default)]
struct Limits {
    vram: Option<u64>,
    min_percent: u64,
}

impl Limits {
    fn parse(args: &[String]) -> Result<Self, &'static str> {
        let mut out = Self::default();
        for pair in args.chunks(2) {
            let n = pair
                .get(1)
                .and_then(|s| s.parse::<u64>().ok())
                .ok_or("Expected a non-negative integer")?;
            match pair[0].as_str() {
                "--max-vram" => out.vram = Some(n),
                "--min-percent" if n <= 100 => out.min_percent = n,
                _ => return Err("Use --max-vram MiB or --min-percent 0..100"),
            }
        }
        Ok(out)
    }

    fn accepts(&self, run: &Run) -> bool {
        self.vram
            .is_none_or(|cap| run.vram.is_some_and(|used| used <= cap))
            && (run.passed as u128) * 100 >= (run.total as u128) * (self.min_percent as u128)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum MemoryAxis {
    Vram,
    Rss,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum SortKey {
    Accuracy,
    Latency,
    P95,
    Tps,
    Ttft,
    Vram,
    Rss,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum OutputFormat {
    Tsv,
    Json,
    Markdown,
}

#[derive(Default)]
pub(crate) struct ParetoSummary {
    pub(crate) choices: Vec<String>,
    pub(crate) dominated: Vec<(String, Vec<String>)>,
    pub(crate) excluded: Vec<(String, String)>,
}

fn compute_pareto(rows: &[Run], axis: MemoryAxis, budget: Option<u64>) -> ParetoSummary {
    let mem_of = |r: &Run| match axis {
        MemoryAxis::Vram => r.vram,
        MemoryAxis::Rss => r.peak_rss_mib,
    };
    let mut candidates: Vec<(&Run, f64, u64)> = Vec::new();
    let mut excluded: Vec<(String, String)> = Vec::new();
    for r in rows {
        match mem_of(r) {
            None => excluded.push((r.model.clone(), "unknown".into())),
            Some(m) if budget.is_some_and(|cap| m > cap) => {
                excluded.push((r.model.clone(), "over budget".into()));
            }
            Some(m) => candidates.push((r, r.accuracy(), m)),
        }
    }
    let dominates = |a: &(&Run, f64, u64), b: &(&Run, f64, u64)| {
        a.1 >= b.1
            && a.0.latency <= b.0.latency
            && a.2 <= b.2
            && (a.1 > b.1 || a.0.latency < b.0.latency || a.2 < b.2)
    };
    let mut choices = Vec::new();
    let mut dominated = Vec::new();
    for item in &candidates {
        let by: Vec<String> = candidates
            .iter()
            .filter(|other| dominates(other, item))
            .map(|other| other.0.model.clone())
            .collect();
        if by.is_empty() {
            choices.push(item.0.model.clone());
        } else {
            dominated.push((item.0.model.clone(), by));
        }
    }
    ParetoSummary {
        choices,
        dominated,
        excluded,
    }
}

struct Config {
    limits: Limits,
    max_rss: Option<u64>,
    max_latency: Option<f64>,
    min_tps: Option<f64>,
    category: Option<String>,
    sort: SortKey,
    memory_axis: MemoryAxis,
    frontier_only: bool,
    extended: bool,
    format: OutputFormat,
    html_out: Option<String>,
    compare_baseline: Option<String>,
    max_accuracy_drop: f64,
    max_latency_increase_pct: f64,
    max_vram_increase_mib: Option<i64>,
    max_rss_increase_mib: Option<i64>,
    fail_on_missing: bool,
    match_single: bool,
}

impl Config {
    fn parse(args: &[String]) -> Result<Self, String> {
        let mut cfg = Self {
            limits: Limits::default(),
            max_rss: None,
            max_latency: None,
            min_tps: None,
            category: None,
            sort: SortKey::Accuracy,
            memory_axis: MemoryAxis::Vram,
            frontier_only: false,
            extended: false,
            format: OutputFormat::Tsv,
            html_out: None,
            compare_baseline: None,
            max_accuracy_drop: 0.0,
            max_latency_increase_pct: 20.0,
            max_vram_increase_mib: None,
            max_rss_increase_mib: None,
            fail_on_missing: false,
            match_single: false,
        };
        let mut i = 0;
        while i < args.len() {
            let flag = args[i].as_str();
            let next_val = |idx: &mut usize, name: &str| -> Result<&str, String> {
                *idx += 1;
                args.get(*idx)
                    .map(String::as_str)
                    .ok_or_else(|| format!("Missing value for {name}"))
            };
            match flag {
                "--frontier" => cfg.frontier_only = true,
                "--extended" => cfg.extended = true,
                "--fail-on-missing" => cfg.fail_on_missing = true,
                "--match-single" => cfg.match_single = true,
                "--max-vram" => {
                    let v = next_val(&mut i, flag)?;
                    let parsed = Limits::parse(&[flag.to_string(), v.to_string()])?;
                    cfg.limits.vram = parsed.vram;
                }
                "--min-percent" => {
                    let v = next_val(&mut i, flag)?;
                    let parsed = Limits::parse(&[flag.to_string(), v.to_string()])?;
                    cfg.limits.min_percent = parsed.min_percent;
                }
                "--max-rss" => {
                    let v = next_val(&mut i, flag)?
                        .parse::<u64>()
                        .map_err(|_| "Expected a non-negative integer for --max-rss")?;
                    cfg.max_rss = Some(v);
                }
                "--max-latency" => {
                    let v = next_val(&mut i, flag)?
                        .parse::<f64>()
                        .ok()
                        .filter(|n| n.is_finite() && *n >= 0.0)
                        .ok_or("Expected a non-negative finite number for --max-latency")?;
                    cfg.max_latency = Some(v);
                }
                "--min-tps" => {
                    let v = next_val(&mut i, flag)?
                        .parse::<f64>()
                        .ok()
                        .filter(|n| n.is_finite() && *n >= 0.0)
                        .ok_or("Expected a non-negative finite number for --min-tps")?;
                    cfg.min_tps = Some(v);
                }
                "--category" => cfg.category = Some(next_val(&mut i, flag)?.to_string()),
                "--sort" => {
                    cfg.sort = match next_val(&mut i, flag)? {
                        "accuracy" => SortKey::Accuracy,
                        "latency" => SortKey::Latency,
                        "p95" => SortKey::P95,
                        "tps" => SortKey::Tps,
                        "ttft" => SortKey::Ttft,
                        "vram" => SortKey::Vram,
                        "rss" => SortKey::Rss,
                        _ => return Err("Use --sort accuracy|latency|p95|tps|ttft|vram|rss".into()),
                    };
                }
                "--memory-axis" => {
                    cfg.memory_axis = match next_val(&mut i, flag)? {
                        "vram" | "vram_mib" => MemoryAxis::Vram,
                        "rss" | "peak_rss_mib" => MemoryAxis::Rss,
                        _ => return Err("Use --memory-axis vram|rss".into()),
                    };
                }
                "--format" => {
                    cfg.format = match next_val(&mut i, flag)? {
                        "tsv" => OutputFormat::Tsv,
                        "json" => OutputFormat::Json,
                        "markdown" | "md" => OutputFormat::Markdown,
                        _ => return Err("Use --format tsv|json|markdown".into()),
                    };
                }
                "--html" => cfg.html_out = Some(next_val(&mut i, flag)?.to_string()),
                "--compare" => cfg.compare_baseline = Some(next_val(&mut i, flag)?.to_string()),
                "--max-accuracy-drop" => {
                    let v = next_val(&mut i, flag)?
                        .parse::<f64>()
                        .ok()
                        .filter(|n| n.is_finite() && (0.0..=1.0).contains(n))
                        .ok_or("Expected 0..1 for --max-accuracy-drop")?;
                    cfg.max_accuracy_drop = v;
                }
                "--max-latency-increase-pct" => {
                    let v = next_val(&mut i, flag)?
                        .parse::<f64>()
                        .ok()
                        .filter(|n| n.is_finite() && *n >= 0.0)
                        .ok_or("Expected non-negative number for --max-latency-increase-pct")?;
                    cfg.max_latency_increase_pct = v;
                }
                "--max-vram-increase-mib" => {
                    let v = next_val(&mut i, flag)?
                        .parse::<i64>()
                        .ok()
                        .filter(|n| *n >= 0)
                        .ok_or("Expected non-negative integer for --max-vram-increase-mib")?;
                    cfg.max_vram_increase_mib = Some(v);
                }
                "--max-rss-increase-mib" => {
                    let v = next_val(&mut i, flag)?
                        .parse::<i64>()
                        .ok()
                        .filter(|n| *n >= 0)
                        .ok_or("Expected non-negative integer for --max-rss-increase-mib")?;
                    cfg.max_rss_increase_mib = Some(v);
                }
                other => return Err(format!("Unknown option: {other}")),
            }
            i += 1;
        }
        Ok(cfg)
    }

    fn accepts(&self, run: &Run) -> bool {
        if !self.max_rss.is_none_or(|cap| run.peak_rss_mib.is_some_and(|used| used <= cap)) {
            return false;
        }
        if !self.max_latency.is_none_or(|cap| run.latency <= cap) {
            return false;
        }
        if !self.min_tps.is_none_or(|min| run.speed.is_some_and(|s| s >= min)) {
            return false;
        }
        if let Some(cat) = self.category.as_deref() {
            if !self.limits.vram.is_none_or(|cap| run.vram.is_some_and(|used| used <= cap)) {
                return false;
            }
            let Some((passed, total, _)) = run.effective_score(Some(cat)) else {
                return false;
            };
            (passed as u128) * 100 >= (total as u128) * (self.limits.min_percent as u128)
        } else {
            self.limits.accepts(run)
        }
    }
}

fn sort_runs(rows: &mut [Run], sort: SortKey, category: Option<&str>) {
    let cmp_opt_asc = |a: Option<f64>, b: Option<f64>| match (a, b) {
        (Some(x), Some(y)) => x.total_cmp(&y),
        (Some(_), None) => std::cmp::Ordering::Less,
        (None, Some(_)) => std::cmp::Ordering::Greater,
        (None, None) => std::cmp::Ordering::Equal,
    };
    let cmp_opt_u64_asc = |a: Option<u64>, b: Option<u64>| match (a, b) {
        (Some(x), Some(y)) => x.cmp(&y),
        (Some(_), None) => std::cmp::Ordering::Less,
        (None, Some(_)) => std::cmp::Ordering::Greater,
        (None, None) => std::cmp::Ordering::Equal,
    };
    rows.sort_by(|a, b| {
        let primary = match sort {
            SortKey::Accuracy => {
                let (ap, at, al) = a.effective_score(category).unwrap_or((a.passed, a.total, a.latency));
                let (bp, bt, bl) = b.effective_score(category).unwrap_or((b.passed, b.total, b.latency));
                (bp as u128 * at as u128)
                    .cmp(&(ap as u128 * bt as u128))
                    .then(al.total_cmp(&bl))
            }
            SortKey::Latency => a.latency.total_cmp(&b.latency),
            SortKey::P95 => cmp_opt_asc(a.p95_s, b.p95_s),
            SortKey::Tps => match (a.speed, b.speed) {
                (Some(x), Some(y)) => y.total_cmp(&x),
                (Some(_), None) => std::cmp::Ordering::Less,
                (None, Some(_)) => std::cmp::Ordering::Greater,
                (None, None) => std::cmp::Ordering::Equal,
            },
            SortKey::Ttft => cmp_opt_asc(a.ttft_s, b.ttft_s),
            SortKey::Vram => cmp_opt_u64_asc(a.vram, b.vram),
            SortKey::Rss => cmp_opt_u64_asc(a.peak_rss_mib, b.peak_rss_mib),
        };
        primary.then(a.model.cmp(&b.model))
    });
}

fn compare_runs(baseline: &[Run], candidate: &[Run], cfg: &Config) -> Result<(bool, Value), String> {
    let base_map: BTreeMap<&str, &Run> = baseline.iter().map(|r| (r.model.as_str(), r)).collect();
    let cand_map: BTreeMap<&str, &Run> = candidate.iter().map(|r| (r.model.as_str(), r)).collect();
    if base_map.len() != baseline.len() || cand_map.len() != candidate.len() {
        return Err("Duplicate model names in comparison input".into());
    }
    let mut pairs: Vec<(&Run, &Run)> = Vec::new();
    let mut missing: Vec<String> = Vec::new();
    let mut new_models: Vec<String> = Vec::new();

    if cfg.match_single && baseline.len() == 1 && candidate.len() == 1 {
        pairs.push((&baseline[0], &candidate[0]));
    } else {
        for (name, b) in &base_map {
            if let Some(c) = cand_map.get(name) {
                pairs.push((*b, *c));
            } else {
                missing.push((*name).to_string());
            }
        }
        for name in cand_map.keys() {
            if !base_map.contains_key(name) {
                new_models.push((*name).to_string());
            }
        }
    }
    if pairs.is_empty() {
        return Err("No matching models between baseline and candidate".into());
    }

    let mut passed = !(cfg.fail_on_missing && !missing.is_empty());
    let mut comparisons = Vec::new();
    for (b, c) in pairs {
        let mut failures = Vec::new();
        let acc_delta = c.accuracy() - b.accuracy();
        if acc_delta < -cfg.max_accuracy_drop - 1e-12 {
            failures.push(format!(
                "accuracy dropped {:.2}% -> {:.2}%",
                b.accuracy() * 100.0,
                c.accuracy() * 100.0
            ));
        }
        let lat_pct = if b.latency == 0.0 {
            if c.latency == 0.0 {
                Some(0.0)
            } else {
                None
            }
        } else {
            Some(((c.latency - b.latency) / b.latency) * 100.0)
        };
        if lat_pct.is_none_or(|p| p > cfg.max_latency_increase_pct + 1e-9) {
            failures.push(format!(
                "median_s increased {:.4}s -> {:.4}s",
                b.latency, c.latency
            ));
        }
        if let (Some(cap), Some(bv), Some(cv)) = (cfg.max_vram_increase_mib, b.vram, c.vram) {
            let delta = cv as i64 - bv as i64;
            if delta > cap {
                failures.push(format!("vram_mib increased +{delta} MiB (max +{cap})"));
            }
        }
        if let (Some(cap), Some(br), Some(cr)) = (cfg.max_rss_increase_mib, b.peak_rss_mib, c.peak_rss_mib) {
            let delta = cr as i64 - br as i64;
            if delta > cap {
                failures.push(format!("peak_rss_mib increased +{delta} MiB (max +{cap})"));
            }
        }
        if !failures.is_empty() {
            passed = false;
        }
        comparisons.push(json!({
            "baseline_model": b.model,
            "model": c.model,
            "status": if failures.is_empty() { "pass" } else { "fail" },
            "accuracy_pp": ((acc_delta * 10000.0).round() / 100.0),
            "median_s_pct": lat_pct.map(|p| (p * 100.0).round() / 100.0),
            "failures": failures,
        }));
    }
    Ok((
        passed,
        json!({
            "passed": passed,
            "comparisons": comparisons,
            "missing_models": missing,
            "new_models": new_models,
        }),
    ))
}

fn format_opt_f(v: Option<f64>, d: usize) -> String {
    v.map_or("-".into(), |n| format!("{n:.d$}"))
}

fn format_opt_u(v: Option<u64>) -> String {
    v.map_or("-".into(), |n| n.to_string())
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let cfg = match Config::parse(&args) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::from(2);
        }
    };
    let mut rows = match rank(io::stdin().lock()) {
        Ok(rows) => rows,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::FAILURE;
        }
    };

    if let Some(base_path) = &cfg.compare_baseline {
        let base_bytes = match fs::read(base_path) {
            Ok(b) => b,
            Err(e) => {
                eprintln!("Failed to read baseline {base_path}: {e}");
                return ExitCode::from(2);
            }
        };
        let base_rows = match rank(base_bytes.as_slice()) {
            Ok(r) => r,
            Err(e) => {
                eprintln!("Invalid baseline {base_path}: {e}");
                return ExitCode::from(2);
            }
        };
        let (ok, report) = match compare_runs(&base_rows, &rows, &cfg) {
            Ok(res) => res,
            Err(e) => {
                eprintln!("{e}");
                return ExitCode::from(2);
            }
        };
        if cfg.format == OutputFormat::Json {
            println!("{}", serde_json::to_string_pretty(&report).unwrap());
        } else {
            println!(
                "REGRESSION_GATE\t{}",
                if ok { "PASS" } else { "FAIL" }
            );
            if let Some(items) = report["comparisons"].as_array() {
                for item in items {
                    let details = item["failures"]
                        .as_array()
                        .map(|arr| {
                            arr.iter()
                                .filter_map(Value::as_str)
                                .collect::<Vec<_>>()
                                .join("; ")
                        })
                        .filter(|s| !s.is_empty())
                        .unwrap_or_else(|| "OK".into());
                    println!(
                        "{}\t{}\t{:+.2}pp\t{}",
                        item["model"].as_str().unwrap_or("-"),
                        item["status"].as_str().unwrap_or("-").to_uppercase(),
                        item["accuracy_pp"].as_f64().unwrap_or(0.0),
                        details
                    );
                }
            }
        }
        return if ok {
            ExitCode::SUCCESS
        } else {
            ExitCode::from(1)
        };
    }

    sort_runs(&mut rows, cfg.sort, cfg.category.as_deref());
    let filtered: Vec<Run> = rows.into_iter().filter(|r| cfg.accepts(r)).collect();
    let budget = match cfg.memory_axis {
        MemoryAxis::Vram => cfg.limits.vram,
        MemoryAxis::Rss => cfg.max_rss,
    };
    let pareto = compute_pareto(&filtered, cfg.memory_axis, budget);
    let front_set: BTreeSet<&str> = pareto.choices.iter().map(String::as_str).collect();
    let displayed: Vec<&Run> = filtered
        .iter()
        .filter(|r| !cfg.frontier_only || front_set.contains(r.model.as_str()))
        .collect();

    if let Some(html_path) = &cfg.html_out {
        let html_rows: Vec<Run> = displayed.iter().map(|r| (*r).clone()).collect();
        let doc = html::render_report(&html_rows, &pareto, cfg.memory_axis, budget);
        if let Err(e) = fs::write(html_path, doc) {
            eprintln!("Failed to write HTML report {html_path}: {e}");
            return ExitCode::FAILURE;
        }
    }

    match cfg.format {
        OutputFormat::Json => {
            let payload = json!({
                "results": displayed.iter().map(|r| json!({
                    "model": r.model,
                    "passed": r.passed,
                    "total": r.total,
                    "accuracy": (r.accuracy() * 10000.0).round() / 10000.0,
                    "median_s": r.latency,
                    "p50_s": r.p50_s,
                    "p95_s": r.p95_s,
                    "p99_s": r.p99_s,
                    "ttft_s": r.ttft_s,
                    "tokens_per_s": r.speed,
                    "vram_mib": r.vram,
                    "non_vram_mib": r.non_vram,
                    "peak_rss_mib": r.peak_rss_mib,
                    "pareto": front_set.contains(r.model.as_str()),
                })).collect::<Vec<_>>(),
                "pareto": {
                    "choices": pareto.choices,
                    "dominated": pareto.dominated.iter().map(|(m, by)| json!({"model": m, "by": by})).collect::<Vec<_>>(),
                    "excluded": pareto.excluded.iter().map(|(m, r)| json!({"model": m, "reason": r})).collect::<Vec<_>>(),
                }
            });
            println!("{}", serde_json::to_string_pretty(&payload).unwrap());
        }
        OutputFormat::Markdown => {
            println!("| Rank | Model | Score | Median (s) | p95 (s) | TTFT (s) | Tokens/s | VRAM (MiB) | RSS (MiB) | Pareto |");
            println!("| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |");
            for (i, r) in displayed.iter().enumerate() {
                let (p, t, m) = r.effective_score(cfg.category.as_deref()).unwrap_or((r.passed, r.total, r.latency));
                println!(
                    "| {} | {} | {}/{} | {:.4} | {} | {} | {} | {} | {} | {} |",
                    i + 1,
                    r.model,
                    p,
                    t,
                    m,
                    format_opt_f(r.p95_s, 4),
                    format_opt_f(r.ttft_s, 4),
                    format_opt_f(r.speed, 2),
                    format_opt_u(r.vram),
                    format_opt_u(r.peak_rss_mib),
                    if front_set.contains(r.model.as_str()) { "yes" } else { "no" },
                );
            }
        }
        OutputFormat::Tsv => {
            if cfg.extended {
                println!("RANK\tMODEL\tSCORE\tMEDIAN_S\tP50_S\tP95_S\tP99_S\tTTFT_S\tTOKENS/S\tVRAM_MIB\tPEAK_RSS_MIB\tPARETO");
                for (i, r) in displayed.iter().enumerate() {
                    let (p, t, m) = r.effective_score(cfg.category.as_deref()).unwrap_or((r.passed, r.total, r.latency));
                    println!(
                        "{}\t{}\t{}/{}\t{:.4}\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{}",
                        i + 1,
                        r.model,
                        p,
                        t,
                        m,
                        format_opt_f(r.p50_s, 4),
                        format_opt_f(r.p95_s, 4),
                        format_opt_f(r.p99_s, 4),
                        format_opt_f(r.ttft_s, 4),
                        format_opt_f(r.speed, 2),
                        format_opt_u(r.vram),
                        format_opt_u(r.peak_rss_mib),
                        if front_set.contains(r.model.as_str()) { "yes" } else { "no" },
                    );
                }
            } else {
                println!("RANK\tMODEL\tSCORE\tMEDIAN_S\tTOKENS/S\tVRAM_MIB");
                for (i, r) in displayed.iter().enumerate() {
                    let (p, t, m) = r.effective_score(cfg.category.as_deref()).unwrap_or((r.passed, r.total, r.latency));
                    let speed = format_opt_f(r.speed, 2);
                    let mem = format_opt_u(r.vram);
                    println!(
                        "{}\t{}\t{}/{}\t{:.4}\t{}\t{}",
                        i + 1,
                        r.model,
                        p,
                        t,
                        m,
                        speed,
                        mem
                    );
                }
            }
        }
    }
    ExitCode::SUCCESS
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn filters() {
        let r = rank(include_bytes!("../example.jsonl").as_slice()).unwrap();
        let limits = Limits::parse(&["--max-vram".into(), "3620".into()]).unwrap();
        assert!(limits.accepts(&r[0]));
        assert!(!limits.accepts(&r[1]) && !limits.accepts(&r[2]));
        assert!(!Limits {
            min_percent: 67,
            vram: None
        }
        .accepts(&r[2]));
        assert!(Limits::parse(&["--min-percent".into(), "101".into()]).is_err());
    }

    #[test]
    fn sorting() {
        let r = rank(include_bytes!("../example.jsonl").as_slice()).unwrap();
        assert_eq!(
            r.iter().map(|x| x.model.as_str()).collect::<Vec<_>>(),
            vec!["quick", "steady", "small"]
        );
        assert_eq!(r[2].speed, None);
    }

    #[test]
    fn invalid_scores() {
        for s in [
            "{}",
            "",
            r#"{"model":"a","passed":2,"total":1,"median_s":1}"#,
            r#"{"model":"a","passed":0,"total":0,"median_s":1}"#,
            r#"{"model":"a","passed":1,"total":1,"median_s":1,"p95_s":-0.1}"#,
            r#"{"model":"a","passed":1,"total":1,"median_s":1,"peak_rss_mib":"bad"}"#,
        ] {
            assert!(rank(s.as_bytes()).is_err(), "expected err for {s}");
        }
    }

    #[test]
    fn parses_v2_fields_and_json_summary() {
        let summary = r#"{
            "results": [
                {
                    "model": "v2-alpha",
                    "passed": 8,
                    "total": 10,
                    "median_s": 0.45,
                    "p50_s": 0.45,
                    "p95_s": 0.72,
                    "p99_s": 0.88,
                    "ttft_s": 0.11,
                    "tokens_per_s": 55.2,
                    "vram_mib": 3200,
                    "non_vram_mib": 256,
                    "peak_rss_mib": 1400,
                    "categories": {
                        "math": {"passed": 4, "total": 5, "median_s": 0.30},
                        "json": {"passed": 4, "total": 5, "median_s": 0.60}
                    }
                }
            ]
        }"#;
        let rows = rank(summary.as_bytes()).unwrap();
        assert_eq!(rows.len(), 1);
        assert_eq!(rows[0].p95_s, Some(0.72));
        assert_eq!(rows[0].ttft_s, Some(0.11));
        assert_eq!(rows[0].peak_rss_mib, Some(1400));
        assert_eq!(rows[0].categories["math"].passed, 4);
    }

    #[test]
    fn pareto_matches_frontier_semantics() {
        let rows = rank(include_bytes!("../example.jsonl").as_slice()).unwrap();
        let p = compute_pareto(&rows, MemoryAxis::Vram, Some(6144));
        assert_eq!(p.choices, vec!["quick"]);
        assert_eq!(p.dominated, vec![("steady".to_string(), vec!["quick".to_string()])]);
        assert_eq!(p.excluded, vec![("small".to_string(), "unknown".to_string())]);
    }

    #[test]
    fn extended_filters_and_sorting() {
        let data = concat!(
            r#"{"model":"a","passed":5,"total":10,"median_s":0.5,"p95_s":0.9,"ttft_s":0.2,"tokens_per_s":20,"vram_mib":2000,"peak_rss_mib":900,"categories":{"math":{"passed":5,"total":5,"median_s":0.4}}}"#,
            "\n",
            r#"{"model":"b","passed":9,"total":10,"median_s":1.2,"p95_s":1.5,"ttft_s":0.08,"tokens_per_s":45,"vram_mib":4000,"peak_rss_mib":1800,"categories":{"math":{"passed":3,"total":5,"median_s":1.0}}}"#,
            "\n"
        );
        let mut rows = rank(data.as_bytes()).unwrap();
        sort_runs(&mut rows, SortKey::Accuracy, Some("math"));
        assert_eq!(rows[0].model, "a");
        sort_runs(&mut rows, SortKey::Tps, None);
        assert_eq!(rows[0].model, "b");
        sort_runs(&mut rows, SortKey::Ttft, None);
        assert_eq!(rows[0].model, "b");
        sort_runs(&mut rows, SortKey::Rss, None);
        assert_eq!(rows[0].model, "a");

        let cfg = Config::parse(&[
            "--max-rss".into(),
            "1000".into(),
            "--min-tps".into(),
            "15".into(),
            "--max-latency".into(),
            "0.6".into(),
        ])
        .unwrap();
        assert!(cfg.accepts(rows.iter().find(|r| r.model == "a").unwrap()));
        assert!(!cfg.accepts(rows.iter().find(|r| r.model == "b").unwrap()));
    }

    #[test]
    fn compare_detects_regressions() {
        let base = rank(r#"{"model":"m1","passed":9,"total":10,"median_s":1.0,"vram_mib":3000,"peak_rss_mib":1200}"#.as_bytes()).unwrap();
        let cand_bad = rank(r#"{"model":"m1","passed":7,"total":10,"median_s":1.4,"vram_mib":3600,"peak_rss_mib":1600}"#.as_bytes()).unwrap();
        let cand_ok = rank(r#"{"model":"m1","passed":9,"total":10,"median_s":1.1,"vram_mib":3100,"peak_rss_mib":1250}"#.as_bytes()).unwrap();

        let cfg = Config::parse(&[
            "--max-accuracy-drop".into(),
            "0.05".into(),
            "--max-latency-increase-pct".into(),
            "15".into(),
            "--max-vram-increase-mib".into(),
            "200".into(),
            "--max-rss-increase-mib".into(),
            "200".into(),
        ])
        .unwrap();

        let (ok_bad, rep_bad) = compare_runs(&base, &cand_bad, &cfg).unwrap();
        assert!(!ok_bad);
        assert_eq!(rep_bad["comparisons"][0]["failures"].as_array().unwrap().len(), 4);

        let (ok_good, _) = compare_runs(&base, &cand_ok, &cfg).unwrap();
        assert!(ok_good);
    }

    #[test]
    fn html_report_escapes_xss_payloads() {
        let nasty = r#"{"model":"<script>alert(1)</script>","passed":1,"total":1,"median_s":0.5,"vram_mib":1000}"#;
        let rows = rank(nasty.as_bytes()).unwrap();
        let pareto = compute_pareto(&rows, MemoryAxis::Vram, Some(2048));
        let doc = html::render_report(&rows, &pareto, MemoryAxis::Vram, Some(2048));
        assert!(!doc.contains("<script>alert(1)</script>"));
        assert!(doc.contains("&lt;script&gt;alert(1)&lt;/script&gt;"));
        assert!(doc.contains("\\u003cscript\\u003ealert(1)\\u003c/script\\u003e"));
        assert!(doc.contains("Content-Security-Policy"));
    }
}
