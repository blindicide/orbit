//! ORBIT 1.0 and opt-in ORBIT-SXS execution, with a private ctypes ABI.
#![deny(unsafe_op_in_unsafe_fn)]

use std::slice;

const READ: u8 = 1;
const WRITE: u8 = 2;
const EXECUTE: u8 = 4;

#[repr(u32)]
#[derive(Clone, Copy)]
enum Stop {
    Budget = 0,
    Trap,
    UnalignedPc,
    ReservedHeader,
    UnknownOpcode,
    InvalidLength,
    UnusedRegister,
    ControlWidth,
    ReservedPayload,
    UnalignedBranch,
    DivideByZero,
    DivisionOverflow,
    AddressRange,
    ReadFault,
    WriteFault,
    ExecuteFault,
    SxsWidth,
}

struct Fault(Stop, u64);

impl From<Stop> for Fault {
    fn from(stop: Stop) -> Self {
        Self(stop, 0)
    }
}

#[repr(C)]
pub struct Region {
    start: u64,
    size: usize,
    data: *mut u8,
    permissions: u8,
}

impl Region {
    fn offset(&self, address: u64) -> Option<usize> {
        let off = address.checked_sub(self.start)?;
        (off < self.size as u64).then_some(off as usize)
    }

    fn read(&self, offset: usize, dest: &mut [u8]) {
        // SAFETY: the caller lends valid, non-overlapping buffers for this call.
        let data = unsafe { slice::from_raw_parts(self.data, self.size) };
        dest.copy_from_slice(&data[offset..][..dest.len()]);
    }

    fn write(&self, offset: usize, source: &[u8]) {
        // SAFETY: as above, and this temporary mutable borrow is exclusive.
        let data = unsafe { slice::from_raw_parts_mut(self.data, self.size) };
        data[offset..][..source.len()].copy_from_slice(source);
    }
}

#[repr(C)]
pub struct Pending {
    start: u64,
    size: usize,
    data: *const u8,
}

#[repr(C)]
pub struct Store {
    start: u64,
    size: usize,
    data: [u8; 8],
}

fn overlay(address: u64, dest: &mut [u8], start: u64, source: &[u8]) {
    let (dest_off, source_off) = if address >= start {
        (0, address - start)
    } else {
        (start - address, 0)
    };
    if dest_off < dest.len() as u64 && source_off < source.len() as u64 {
        let dest = &mut dest[dest_off as usize..];
        let source = &source[source_off as usize..];
        let n = dest.len().min(source.len());
        dest[..n].copy_from_slice(&source[..n]);
    }
}

struct Memory<'a> {
    regions: &'a [Region],
    pending: &'a [Pending],
    transactional: bool,
    stores: &'a mut Vec<Store>,
}

impl Memory<'_> {
    #[inline]
    fn span(&self, address: u64, perm: u8) -> Result<(&Region, usize), Fault> {
        for region in self.regions {
            if let Some(offset) = region.offset(address) {
                if region.permissions & perm != 0 {
                    return Ok((region, offset));
                }
                break;
            }
        }
        let stop = match perm {
            READ => Stop::ReadFault,
            WRITE => Stop::WriteFault,
            _ => Stop::ExecuteFault,
        };
        Err(Fault(stop, address))
    }

    #[inline]
    fn read(&self, address: u64, size: usize, perm: u8) -> Result<u64, Fault> {
        if address.checked_add(size as u64 - 1).is_none() {
            return Err(Stop::AddressRange.into());
        }
        let mut bytes = [0; 8];
        let mut done = 0;
        while done < size {
            let (region, offset) = self.span(address + done as u64, perm)?;
            let n = (size - done).min(region.size - offset);
            region.read(offset, &mut bytes[done..done + n]);
            done += n;
        }
        for entry in self.pending {
            // SAFETY: lent by the adapter, including for empty entries.
            let source = unsafe { slice::from_raw_parts(entry.data, entry.size) };
            overlay(address, &mut bytes[..size], entry.start, source);
        }
        for entry in self.stores.iter() {
            overlay(address, &mut bytes[..size], entry.start, &entry.data[..entry.size]);
        }
        Ok(u64::from_le_bytes(bytes))
    }

    fn write(&mut self, address: u64, size: usize, value: u64) -> Result<(), Fault> {
        if address.checked_add(size as u64 - 1).is_none() {
            return Err(Stop::AddressRange.into());
        }
        // Validate all spans before writing any bytes. At most eight single-byte spans.
        let mut spans = [None; 8];
        let mut done = 0;
        let mut count = 0;
        while done < size {
            let (region, offset) = self.span(address + done as u64, WRITE)?;
            let n = (size - done).min(region.size - offset);
            spans[count] = Some((region, offset, done, n));
            done += n;
            count += 1;
        }
        let data = value.to_le_bytes();
        if self.transactional {
            self.stores.push(Store { start: address, size, data });
        } else {
            for (region, offset, start, n) in spans.into_iter().take(count).flatten() {
                region.write(offset, &data[start..start + n]);
            }
        }
        Ok(())
    }
}

#[repr(C)]
pub struct State {
    registers: [u64; 32],
    pc: u64,
    steps: u64,
    detail: u64,
    stores: *const Store,
    store_count: usize,
}

fn signed(value: u64, width: u32) -> i64 {
    ((value << (64 - width)) as i64) >> (64 - width)
}

fn step<const SXS: bool>(memory: &mut Memory<'_>, state: &mut State) -> Result<Option<u64>, Fault> {
    let pc = state.pc;
    if pc & 3 != 0 {
        return Err(Fault(Stop::UnalignedPc, pc));
    }
    let word = memory.read(pc, 4, EXECUTE)? as u32;
    if word >> 27 != 0 {
        return Err(Stop::ReservedHeader.into());
    }
    let op = (word >> 2) & 255;
    let max_op = if SXS { 35 } else { 31 };
    if !(1..=max_op).contains(&op) {
        return Err(Stop::UnknownOpcode.into());
    }
    let indexed = (27..=30).contains(&op);
    let payload = matches!(op, 1 | 16..=18) || indexed;
    if word & 3 != if payload { 2 } else { 0 } {
        return Err(Stop::InvalidLength.into());
    }
    let d = ((word >> 10) & 31) as usize;
    let a = ((word >> 15) & 31) as usize;
    let b = ((word >> 20) & 31) as usize;
    let unused = match op {
        1 | 17 => a | b,
        2 | 14 | 15 | 19 | 32..=35 => b,
        16 | 18 => d | a | b,
        31 => d | b,
        _ => 0,
    };
    if unused != 0 {
        return Err(Stop::UnusedRegister.into());
    }
    let width = 8 << ((word >> 25) & 3);
    if matches!(op, 16..=18 | 31) && width != 64 {
        return Err(Stop::ControlWidth.into());
    }
    if SXS && op >= 32 && width != 32 {
        return Err(Stop::SxsWidth.into());
    }
    let (imm, mut next) = if payload {
        let start = pc.checked_add(4).ok_or(Stop::AddressRange)?;
        let imm = memory.read(start, 8, EXECUTE)?;
        if indexed && imm >> 34 != 0 {
            return Err(Stop::ReservedPayload.into());
        }
        (imm, pc.wrapping_add(12))
    } else {
        (0, pc.wrapping_add(4))
    };
    let r = &mut state.registers;
    let mask = u64::MAX >> (64 - width);
    let (x, y) = (r[a] & mask, r[b] & mask);
    let size = width as usize / 8;
    // Opcode numbers and operand shapes are fixed by ISA-1.0.md and ISA-SXS-1.0.md.
    let result = match op {
        1 => imm,
        2 => x,
        3 => x.wrapping_add(y),
        4 => x.wrapping_sub(y),
        5 => x & y,
        6 => x | y,
        7 => x ^ y,
        8 if r[b] < width as u64 => x << r[b],
        9 if r[b] < width as u64 => x >> r[b],
        8 | 9 => 0,
        10 => (signed(x, width) >> r[b].min(u64::from(width - 1))) as u64,
        11 => u64::from(x == y),
        12 => u64::from(x < y),
        13 => u64::from(signed(x, width) < signed(y, width)),
        14 => memory.read(r[a], size, READ)?,
        15 => {
            memory.write(r[a], size, r[d])?;
            0
        }
        16 | 17 | 31 => {
            if op != 17 || r[d] != 0 {
                next = if op == 31 { r[a] } else { imm };
                if next & 3 != 0 {
                    return Err(Stop::UnalignedBranch.into());
                }
            }
            0
        }
        18 => return Ok(Some(imm)),
        19 => signed(x, width) as u64,
        20 => x.wrapping_mul(y),
        21 => ((u128::from(x) * u128::from(y)) >> width) as u64,
        22 => ((i128::from(signed(x, width)) * i128::from(signed(y, width))) >> width) as u64,
        23..=26 => {
            if y == 0 {
                return Err(Stop::DivideByZero.into());
            }
            match op {
                23 => x / y,
                25 => x % y,
                _ => {
                    let (sx, sy) = (signed(x, width), signed(y, width));
                    if x == 1 << (width - 1) && sy == -1 {
                        return Err(Stop::DivisionOverflow.into());
                    }
                    (if op == 24 { sx / sy } else { sx % sy }) as u64
                }
            }
        }
        27..=30 => {
            let addr = r[a].wrapping_add(r[b] << (imm >> 32))
                .wrapping_add((imm as i32 as i64) as u64);
            match op {
                27 => addr,
                28 => memory.read(addr, size, READ)?,
                29 => {
                    memory.write(addr, size, r[d])?;
                    0
                }
                _ => r[d].wrapping_add(memory.read(addr, size, READ)?),
            }
        }
        32..=35 if SXS => {
            let x = x as u32;
            u64::from(match op {
                32 => x.rotate_right(2) ^ x.rotate_right(13) ^ x.rotate_right(22),
                33 => x.rotate_right(6) ^ x.rotate_right(11) ^ x.rotate_right(25),
                34 => x.rotate_right(7) ^ x.rotate_right(18) ^ (x >> 3),
                _ => x.rotate_right(17) ^ x.rotate_right(19) ^ (x >> 10),
            })
        }
        _ => unreachable!(),
    };
    if !matches!(op, 15..=17 | 29 | 31) {
        r[d] = if op == 19 { result } else { result & mask };
    }
    state.pc = next;
    Ok(None)
}

#[no_mangle]
pub extern "C" fn orbit_loop_abi() -> u32 {
    1
}

#[no_mangle]
pub extern "C" fn orbit_loop_new() -> *mut Vec<Store> {
    Box::into_raw(Box::new(Vec::new()))
}

/// # Safety
/// `stores` must be a live handle from `orbit_loop_new`, used exclusively.
#[no_mangle]
pub unsafe extern "C" fn orbit_loop_free(stores: *mut Vec<Store>) {
    unsafe { drop(Box::from_raw(stores)) };
}

/// # Safety
/// All nonempty pointers cover their declared lengths,
/// are suitably aligned, and remain live and unmodified by the caller throughout
/// the call. Region backing stores are mutually disjoint, writable and do not
/// alias any other argument. The journal handle is exclusive. The returned store
/// array is read-only and valid until the next call with this handle or its free.
#[no_mangle]
pub unsafe extern "C" fn orbit_loop_run(
    state: &mut State,
    regions: *const Region,
    region_count: usize,
    pending: *const Pending,
    pending_count: usize,
    transactional: u8,
    stores: &mut Vec<Store>,
    budget: u64,
) -> u32 {
    unsafe { run::<false>(state, regions, region_count, pending, pending_count, transactional, stores, budget) }
}

/// Run with ORBIT-SXS enabled. This optional entry point uses ABI 1 layouts.
///
/// # Safety
/// Same caller requirements as `orbit_loop_run`.
#[no_mangle]
pub unsafe extern "C" fn orbit_loop_run_sxs(
    state: &mut State,
    regions: *const Region,
    region_count: usize,
    pending: *const Pending,
    pending_count: usize,
    transactional: u8,
    stores: &mut Vec<Store>,
    budget: u64,
) -> u32 {
    unsafe { run::<true>(state, regions, region_count, pending, pending_count, transactional, stores, budget) }
}

unsafe fn run<const SXS: bool>(
    state: &mut State,
    regions: *const Region,
    region_count: usize,
    pending: *const Pending,
    pending_count: usize,
    transactional: u8,
    stores: &mut Vec<Store>,
    budget: u64,
) -> u32 {
    stores.clear();
    let mut memory = Memory {
        regions: if region_count == 0 { &[] } else { unsafe { slice::from_raw_parts(regions, region_count) } },
        pending: if pending_count == 0 { &[] } else { unsafe { slice::from_raw_parts(pending, pending_count) } },
        transactional: transactional != 0,
        stores,
    };
    state.steps = 0;
    let mut stop = Stop::Budget;
    while state.steps < budget {
        match step::<SXS>(&mut memory, state) {
            Ok(None) => state.steps += 1,
            Ok(Some(reason)) => {
                state.steps += 1;
                state.detail = reason;
                stop = Stop::Trap;
                break;
            }
            Err(Fault(kind, detail)) => {
                state.detail = detail;
                stop = kind;
                break;
            }
        }
    }
    state.stores = stores.as_ptr();
    state.store_count = stores.len();
    stop as u32
}
