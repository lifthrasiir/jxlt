use jxlt_asm::{Options, assemble};

fn asm(src: &str) -> Vec<u8> {
    match assemble("<test>", src, &Options::default()) {
        Ok(b) => b,
        Err(e) => panic!("{e}"),
    }
}

fn asm_err(src: &str) -> String {
    match assemble("<test>", src, &Options::default()) {
        Ok(b) => panic!("unexpected success: {b:02x?}"),
        Err(e) => e.to_string(),
    }
}

#[test]
fn raw_items() {
    assert_eq!(asm(r#"x"ff 0a""#), [0xff, 0x0a]);
    // u3 5 = bits 1,0,1 ; b"0110 0" ; total 8 bits
    // stream order: 1 0 1 0 1 1 0 0 -> byte 0b0011_0101
    assert_eq!(asm(r#"u3 5 b"01100""#), [0x35]);
    assert_eq!(asm(r#"u1 1 align "JX""#), [0x01, b'J', b'X']);
    assert_eq!(asm("be32 0x0102_0304"), [1, 2, 3, 4]);
    assert_eq!(asm("u4 0xa x\"ff\" u4 0x5"), [0xfa, 0x5f]);
    assert_eq!(asm("u64 0x0102030405060708"), [8, 7, 6, 5, 4, 3, 2, 1]);
    assert_eq!(asm("u8 true u8 false"), [1, 0]);
}

#[test]
fn u32_encoding() {
    // selector auto: 1080 does not fit u9+1 -> sel 1, u13 (1079)
    let b = asm("U32[u9+1 | u13+1 | u18+1 | u30+1] 1080 align");
    let v = u16::from_le_bytes([b[0], b[1]]) as u32;
    assert_eq!(v & 3, 1);
    assert_eq!((v >> 2) & 0x1fff, 1079);
    // explicit selector, constant distributions
    assert_eq!(asm("U32[0|1|u4+2|u6+18].1 1 U32[0|1|u4+2|u6+18] 0 U32[0|1|u4+2|u6+18] 5 align"), [0xe1, 0]);
    assert!(asm_err("U32[0|1|u4+2|u6+18].0 1 align").contains("does not fit"));
    assert!(asm_err("U32[0|1|2] 1").contains("exactly 4"));
}

#[test]
fn u64_encoding() {
    assert_eq!(asm("U64 0 u6 0"), [0]);
    assert_eq!(asm("U64 16 u2 0"), [0b1111_01]);
    assert_eq!(asm("U64 17 u6 0"), [0b10, 0]);
    // 273: sel 3, u12 273, stop bit 0 -> 2 + 12 + 1 = 15 bits
    let b = asm("U64 273 u1 0");
    let v = u16::from_le_bytes([b[0], b[1]]);
    assert_eq!(v & 3, 3);
    assert_eq!((v >> 2) & 0xfff, 273);
    assert_eq!(v >> 14, 0);
    // non-canonical forms
    assert_eq!(asm("U64.3 5 u1 0").len(), 2);
    let b = asm("U64.3+2 5 align");
    // 2 + 12 + 2*9 + 1 = 33 bits
    assert_eq!(b.len(), 5);
    assert!(asm_err("U64.1 0 align").contains("does not fit"));
    // max value: 7 chunks, no stop bit: 2+12+6*9+5 = 73 bits
    assert_eq!(asm("U64 0xffff_ffff_ffff_ffff align").len(), 10);
}

#[test]
fn f16_values() {
    assert_eq!(asm("F16 1.5"), [0x00, 0x3e]);
    assert_eq!(asm("F16 0x7e01"), [0x01, 0x7e]);
    assert!(asm_err("F16 0.1").contains("not exactly representable"));
    // Exponent forms without a `.` are not integer tokens: they must reach
    // the F16 literal scanner, however the encoding is given.
    assert_eq!(asm("F16 1e3"), [0xd0, 0x63]);
    assert_eq!(asm("%def H = F16\nH 5e-1"), [0x00, 0x38]);
    assert_eq!(asm("x: F16 1e3"), [0xd0, 0x63]);
    assert_eq!(asm("%field A.s = F16\nA { s: 1e3 s: 5E-1 }"), [0xd0, 0x63, 0x00, 0x38]);
    assert!(asm_err("u8 12ab").contains("malformed integer literal"));
}

#[test]
fn labels_and_exprs() {
    let src = r#"
        $b Box { be32 =bytes($b) "ftyp" "jxl " be32 0 "jxl " }
        $c { be16 =bytes($.) be16 =end($c)/8 be16 =start($c)/8 }
        u8 =bits($b) / 8 - 20 + zz(-3)
    "#;
    let b = asm(src);
    assert_eq!(&b[0..4], &[0, 0, 0, 20]);
    assert_eq!(&b[20..26], &[0, 6, 0, 26, 0, 20]);
    assert_eq!(b[26], 5);
}

#[test]
fn relaxation() {
    // The TOC entry depends on the section length, which is past the TOC.
    let mut src = String::from("%prelude \"jxl-2024\"\nTOC { entry: =bytes($s) align }\n$s { ");
    for _ in 0..2000 {
        src.push_str("x\"00\" ");
    }
    src.push('}');
    let b = asm(&src);
    // 2000 needs selector 1: 2 + 14 bits = 2 bytes
    assert_eq!(b.len(), 2 + 2000);
    let v = u16::from_le_bytes([b[0], b[1]]);
    assert_eq!(v & 3, 1);
    assert_eq!((v >> 2) as u32 + 1024, 2000);
}

#[test]
fn positions() {
    asm("@0 u3 1 @0.3 @.3 u5 0 @1 x\"00\" @2");
    assert!(asm_err("u3 1 @1").contains("position mismatch"));
    let ok = assemble("<t>", "u3 1 @1 u5 0", &Options { check_pos: false });
    assert!(ok.is_ok());
}

#[test]
fn streams_and_splice() {
    let src = r#"
        %stream file {
            $p0 { be32 =bytes($p0) "jxlp" %splice cs[0, $mid] }
            $p1 { be32 =bytes($p1) "jxlp" %splice cs[$mid, end] }
        }
        %stream cs { x"ff0a" u3 1 align $mid; x"aabb" }
    "#;
    let b = asm(src);
    assert_eq!(b, [0, 0, 0, 11, b'j', b'x', b'l', b'p', 0xff, 0x0a, 0x01, 0, 0, 0, 10, b'j', b'x', b'l', b'p', 0xaa, 0xbb]);
    let e = asm_err("%stream a { %splice b[0, end] } %stream b { %splice a[0, end] }");
    assert!(e.contains("cycle"), "{e}");
    let e = asm_err("%stream a { %splice b[0, $m] } %stream b { u3 0 $m; u5 0 }");
    assert!(e.contains("not byte aligned"), "{e}");
}

#[test]
fn output_selection() {
    assert_eq!(asm("%output b %stream a { x\"01\" } %stream b { x\"02\" }"), [2]);
    assert_eq!(asm("%stream a { x\"01\" } %stream b { x\"02\" }"), [1]);
}

#[test]
fn prelude_fields_and_defs() {
    let src = r#"
        %prelude "jxl-2024"
        %def Dim = U32[u9+1 | u13+1 | u18+1 | u30+1]
        %field SizeHeader.height = Dim
        %field SizeHeader.small = u1
        SizeHeader { small: 0 height: 1080 }
        SizeHeader { small: false height: Dim.2 1080 }
        align
    "#;
    let b = asm(src);
    assert!(!b.is_empty());
    let e = asm_err("Foo { bar: 1 }");
    assert!(e.contains("no %field for `Foo.bar`"), "{e}");
}

#[test]
fn annotations_views_comments() {
    let src = r#"
        # comment
        SizeHeader <a="x > y" b=<nested>> {
            u8 1 <c=3 t=17 v=41>
            %view brotli { x"00" <foo> "}" { nested } }
        }
        <!error "broken">
    "#;
    assert_eq!(asm(src), [1]);
}

#[test]
fn errors() {
    assert!(asm_err("u3 1").contains("not a byte boundary"));
    assert!(asm_err("u3 8 u5 0").contains("does not fit"));
    assert!(asm_err("u8 =bytes($nope)").contains("undefined label"));
    assert!(asm_err("$a u8 0 $a u8 0").contains("already defined"));
    assert!(asm_err("u8 =1/0").contains("division by zero"));
    assert!(asm_err("u8 =3/2").contains("inexact"));
    assert!(asm_err("frob 3").contains("neither an encoding"));
    assert!(asm_err("u8 1 align u8 =bits($.)").contains("outside of a block"));
}

#[test]
fn symbol_repeat() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../corpus/cases/modular/seed_gradient_ans.jxlt");
    let src = std::fs::read_to_string(path).unwrap();
    let rep = src
        .replace("zz(5) 0 0 0 zz(5) 0 0 0", "zz(5) 0*3 zz(5) 0*3")
        .replace("zz(-3) 0 0 0 0 0 0 0 0 0 0 0", "zz(-3) 0*11")
        .replace("zz(10) zz(2) zz(2) zz(2)", "zz(10) zz(2)*3")
        .replace("{ 1:0 2:5 3:0 4:0 5:0 }", "{ 1:0 2:5 3:0 4:0*1 5:0 }");
    assert_ne!(rep, src);
    assert_eq!(asm(&rep), asm(&src));
    assert!(asm_err("$c %code { ctxs=1 hybrid=(4,0,0) prefix }\n%symbols $c { 0:1*x }").contains("expected integer"));
}

#[test]
fn nested_map_keys() {
    let code = |extra: &str| {
        format!("$c %code {{ ctxs=3 hybrid=(4,0,0) map=[0 1 0] map.method=entropy {extra} }}\n%symbols $c {{ 0:1 1:2 2:3 }}\nalign\n")
    };
    let plain = asm(&code(""));
    // The default nested code, spelled out, gives the same bits.
    assert_eq!(asm(&code("map.hybrid=(4,0,0)")), plain);
    // LZ77 in the nested code (allowed for maps of more than 2 entries).
    assert_ne!(asm(&code("map.lz77=(224,3,0,0,0)")), plain);
    assert!(asm_err(&code("map.ctxs=2")).contains("one context"));
    let simple = "$c %code { ctxs=3 hybrid=(4,0,0) map=[0 1 0] map.method=simple map.prefix }\n%symbols $c { 0:1 }\n";
    assert!(asm_err(simple).contains("map.method=entropy"));
}
