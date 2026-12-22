/* SPDX-License-Identifier: AGPL-3.0-or-later */
/* Calls the Rust function that rust/src/lib.rs exports with C linkage (Edge.evidence_type "rust_c_ffi_call"). */
extern unsigned int pump_level(unsigned int handle);

unsigned int read_level(void) {
    return pump_level(1);
}
