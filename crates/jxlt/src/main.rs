use std::io::{Read, Write};
use std::process::ExitCode;

use jxlt_dump::print::PosMode;

const USAGE: &str = "usage:
  jxlt dump [--pos=none|blocks|all] [--no-prelude] [--frozen]
            [--collapse=SECTION,...]  (kind names, labels like f0s3, or all) <in.jxl|-> [-o out.jxlt]
  jxlt asm [--no-pos-check] <in.jxlt|-> [-o out.jxl]
  jxlt fmt [--canonical|--expand] <in.jxlt|-> [-o out.jxlt]
                              fix position assertions; or re-dump (shortest / fully frozen)
  jxlt lint <in.jxlt|->        assemble, re-dump and compare field sequences
  jxlt verify <in.jxl|->      dump, reassemble and compare; summarize annotations";

fn read_input(path: &str) -> std::io::Result<Vec<u8>> {
    if path == "-" {
        let mut v = Vec::new();
        std::io::stdin().read_to_end(&mut v)?;
        Ok(v)
    } else {
        std::fs::read(path)
    }
}

fn write_output(path: Option<&str>, data: &[u8]) -> std::io::Result<()> {
    match path {
        None | Some("-") => std::io::stdout().write_all(data),
        Some(p) => std::fs::write(p, data),
    }
}

fn run() -> Result<(), String> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let Some(cmd) = args.first() else { return Err(USAGE.into()) };
    let mut input = None;
    let mut output = None;
    let mut flags = Vec::new();
    let mut it = args[1..].iter();
    while let Some(a) = it.next() {
        if a == "-o" {
            output = Some(it.next().ok_or(USAGE)?.clone());
        } else if a.starts_with("--") {
            flags.push(a.clone());
        } else if input.is_none() {
            input = Some(a.clone());
        } else {
            return Err(USAGE.into());
        }
    }
    let input = input.ok_or(USAGE)?;
    let data = read_input(&input).map_err(|e| format!("{input}: {e}"))?;
    match cmd.as_str() {
        "dump" => {
            let mut opts = jxlt_dump::Options::default();
            for f in &flags {
                match f.as_str() {
                    "--pos=none" => opts.pos = PosMode::None,
                    "--pos=blocks" => opts.pos = PosMode::Blocks,
                    "--pos=all" => opts.pos = PosMode::All,
                    "--no-prelude" => opts.no_prelude = true,
                    "--frozen" => opts.frozen = true,
                    f if f.starts_with("--collapse=") => {
                        opts.collapse.extend(f["--collapse=".len()..].split(',').map(str::to_string))
                    }
                    _ => return Err(format!("unknown flag {f}\n{USAGE}")),
                }
            }
            let text = jxlt_dump::dump(&data, &opts);
            write_output(output.as_deref(), text.as_bytes()).map_err(|e| e.to_string())
        }
        "asm" => {
            let mut opts = jxlt_asm::Options::default();
            for f in &flags {
                match f.as_str() {
                    "--no-pos-check" => opts.check_pos = false,
                    _ => return Err(format!("unknown flag {f}\n{USAGE}")),
                }
            }
            let src = text_input(&input, data)?;
            let out = jxlt_asm::assemble(&input, &src, &opts).map_err(|e| e.to_string())?;
            write_output(output.as_deref(), &out).map_err(|e| e.to_string())
        }
        "fmt" => {
            let mut mode = jxlt_dump::fmt::Mode::Positions;
            for f in &flags {
                mode = match f.as_str() {
                    "--canonical" => jxlt_dump::fmt::Mode::Canonical,
                    "--expand" => jxlt_dump::fmt::Mode::Expand,
                    _ => return Err(format!("unknown flag {f}\n{USAGE}")),
                };
            }
            let src = text_input(&input, data)?;
            let r = jxlt_dump::fmt::fmt(&input, &src, mode)?;
            for n in &r.notes {
                eprintln!("{n}");
            }
            write_output(output.as_deref(), r.text.as_bytes()).map_err(|e| e.to_string())
        }
        "lint" => {
            if let Some(f) = flags.first() {
                return Err(format!("unknown flag {f}\n{USAGE}"));
            }
            let src = text_input(&input, data)?;
            let diags = jxlt_dump::lint::lint(&input, &src)?;
            if diags.is_empty() {
                println!("{input}: ok");
                Ok(())
            } else {
                Err(diags.join("\n"))
            }
        }
        "verify" => {
            if let Some(f) = flags.first() {
                return Err(format!("unknown flag {f}\n{USAGE}"));
            }
            let text = jxlt_dump::dump(&data, &Default::default());
            let out = jxlt_asm::assemble(&input, &text, &Default::default())
                .map_err(|e| format!("{input}: the dump does not assemble: {e}"))?;
            if out != data {
                let at = out.iter().zip(&data).position(|(a, b)| a != b).unwrap_or(out.len().min(data.len()));
                return Err(format!(
                    "{input}: MISMATCH at byte {at} (reassembled {} bytes, original {})",
                    out.len(),
                    data.len()
                ));
            }
            let count = |pat: &str| text.matches(pat).count();
            println!(
                "{input}: ok, {} bytes round-trip; {} error, {} unsupported, {} truncated annotations",
                data.len(),
                count("<!") - count("<!truncated"),
                count("<unsupported"),
                count("<!truncated")
            );
            Ok(())
        }
        _ => Err(USAGE.into()),
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}

/// The JXLT text of an input; a JPEG XL file gets a pointed message.
fn text_input(input: &str, data: Vec<u8>) -> Result<String, String> {
    let binary = data.starts_with(&[0xff, 0x0a]) || data.starts_with(&jxlt_dump::container::SIGNATURE);
    String::from_utf8(data).map_err(|_| {
        if binary {
            format!("{input}: this is a JPEG XL file, not JXLT text; `jxlt dump` it first (or use `jxlt verify`)")
        } else {
            format!("{input}: not UTF-8, so not JXLT text")
        }
    })
}
