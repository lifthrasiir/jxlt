//! Standard preludes: flat, declarative `%def` / `%field` tables.

pub fn get(name: &str) -> Option<&'static str> {
    match name {
        "jxl-2024" => Some(include_str!("../prelude/jxl-2024.jxlt")),
        _ => None,
    }
}
