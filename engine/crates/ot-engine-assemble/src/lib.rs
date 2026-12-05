//! Transcript post-processing, ported from the Python pipeline with Python as the golden oracle:
//! sentence splitting, segment dedup, speaker assignment and boundary resolution (Wave 2 plan
//! section 6, L2-D). It depends on no other engine crate.

#![forbid(unsafe_code)]
