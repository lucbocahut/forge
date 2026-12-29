# Format, check, build and test Rust. One exact version; the targets for iPhones are only on the Mac, where the app is built.
ARG PARENT
FROM ${PARENT}
USER root
COPY install.py cargo.py cargo.toml /tmp/rust/
RUN python3 -I /tmp/rust/install.py && install -m 0755 /tmp/rust/cargo.py /usr/local/bin/cargo && ln -s cargo /usr/local/bin/rustup \
    && install -m 0644 /tmp/rust/cargo.toml /opt/forge/cargo.toml && install -D -m 0644 /dev/null /opt/forge/sources/rust && rm -r /tmp/rust \
    && for name in rustc rustdoc rustfmt cargo-fmt cargo-clippy clippy-driver; do ln -s ../rust/bin/$name /usr/local/bin/$name; done
COPY --chmod=0755 prove.sh /opt/forge/proofs/rust
USER 1000:1000
