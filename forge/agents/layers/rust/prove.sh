#!/bin/sh
# Format, lint and test; notice each kind of mistake; stay quiet about iPhone targets; say plainly when another version is needed.
set -eu
mkdir -p "$HOME" /work/rust/src; cd /work/rust
printf '[package]\nname = "proof"\nversion = "0.1.0"\nedition = "2024"\n' > Cargo.toml
pin() { printf '[toolchain]\nchannel = "%s"\ncomponents = ["rustfmt", "clippy"]\ntargets = ["aarch64-apple-ios", "aarch64-apple-ios-sim"]\n' "$1" > rust-toolchain.toml; }
code() { printf 'pub fn add(a: u32, b: u32) -> u32 {\n    %s\n}\n\n#[test]\nfn adds() {\n    assert_eq!(add(1, 1), 2);\n}\n' "$1" > src/lib.rs; }
refused() { if "$@" > said 2>&1; then echo "not noticed: $*"; exit 1; fi; }
pin "$(cat /usr/local/rust/version)"
code 'a + b'
cargo fmt --check
cargo clippy --quiet -- --deny warnings
cargo test --quiet > said 2>&1 || { cat said; exit 1; }
code 'a  +  b'; refused cargo fmt --check
code 'return a + b;'; refused cargo clippy --quiet -- --deny warnings
code 'a * b'; refused cargo test --quiet
grep -q 'adds' said
code 'a + b'; pin 1.0.0
code=0; cargo test > said 2>&1 || code=$?
test $code = 78 && grep -q 'Rust 1.0.0 is missing' said
code=0; rustup target add aarch64-apple-ios > said 2>&1 || code=$?
test $code = 78
if touch /usr/local/rust/bin/x 2>/dev/null; then echo 'Rust itself can be changed'; exit 1; fi
echo proof-ok
