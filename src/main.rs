//! Rank comparable bench.py JSONL rows. Never merge medians across runs.
use serde_json::Value;
use std::io::{self, BufRead};
use std::process::ExitCode;

#[derive(Debug)]
struct Run {
    model: String,
    passed: u64,
    total: u64,
    latency: f64,
    speed: Option<f64>,
    vram: Option<u64>,
}
fn parse(s: &str) -> Option<Run> {
    let row: Value = serde_json::from_str(s).ok()?;
    let model = row["model"].as_str()?;
    let passed = row["passed"].as_u64()?;
    let total = row["total"].as_u64()?;
    let latency = row["median_s"].as_f64()?;
    if model.trim().is_empty()
        || model.chars().any(char::is_control)
        || total == 0
        || passed > total
        || latency < 0.0
    {
        return None;
    }
    let speed = match &row["tokens_per_s"] {
        Value::Null => None,
        x => Some(x.as_f64().filter(|n| *n >= 0.)?),
    };
    let vram = match &row["vram_mib"] {
        Value::Null => None,
        x => Some(x.as_u64()?),
    };
    Some(Run {
        model: model.to_string(),
        passed,
        total,
        latency,
        speed,
        vram,
    })
}
fn rank(reader: impl BufRead) -> Result<Vec<Run>, String> {
    let mut rows = Vec::new();
    for (i, line) in reader.lines().enumerate() {
        let s = line.map_err(|e| e.to_string())?;
        if s.trim().is_empty() {
            continue;
        }
        let run = parse(&s).ok_or_else(|| format!("Invalid score at line {}", i + 1))?;
        rows.push(run);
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
fn main() -> ExitCode {
    let limits = match Limits::parse(&std::env::args().skip(1).collect::<Vec<_>>()) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::from(2);
        }
    };
    let rows = match rank(io::stdin().lock()) {
        Ok(rows) => rows,
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::FAILURE;
        }
    };
    println!("RANK\tMODEL\tSCORE\tMEDIAN_S\tTOKENS/S\tVRAM_MIB");
    for (i, r) in rows.iter().filter(|r| limits.accepts(r)).enumerate() {
        let speed = r.speed.map_or("-".into(), |n| format!("{n:.2}"));
        let mem = r.vram.map_or("-".into(), |n| n.to_string());
        println!(
            "{}\t{}\t{}/{}\t{:.4}\t{}\t{}",
            i + 1,
            r.model,
            r.passed,
            r.total,
            r.latency,
            speed,
            mem
        )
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
        ] {
            assert!(rank(s.as_bytes()).is_err());
        }
    }
}
