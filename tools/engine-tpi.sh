#!/bin/sh
# PRUEBA: nombre del que habla en la pantalla del walkie (SS-TPI, ETSI EN 300 392-12-3).
# Si la variable EA_TPI_TEXT tiene texto, la BTS lo manda como nombre («mnemonic») del que habla
# en las llamadas de grupo: PDU INFORM dentro del elemento Facility del D-SETUP y del D-TX GRANTED.
# Sin la variable, el motor emite exactamente lo mismo que antes. Texto fijo, 10 caracteres máximo:
# con más, el D-TX GRANTED no cabe en un slot robado y el motor lo manda por el canal de control,
# donde los walkies que están en la llamada no lo oyen.
# Si el código del motor cambia y no encaja, avisa y se compila sin esto.
# Uso: engine-tpi.sh <carpeta del código de bost-flowstation>
D="${1:-.}"
python3 - "$D/crates/tetra-entities/src/cmce/subentities/cc_bs" <<'PY' || echo "engine-tpi: aviso, no se aplicó el nombre del que habla" >&2
import sys
base = sys.argv[1]
FN = r'''
/// EA Station: most characters (8-bit Latin-1) of the talking party name. One more and the
/// D-TX GRANTED no longer fits one stolen slot, so it would leave on the control channel.
const EA_TPI_MAX_CHARS: usize = 10;

/// EA Station: Facility element with the SS-TPI INFORM PDU (EN 300 392-12-3 table 14) that gives
/// the name of the talking party. On the downlink the element holds just the SS PDU, without
/// routeing or MNI (EN 300 392-9 clause 7.2.1). None when there is no usable name.
fn ea_tpi_inform(name: &str) -> Option<tetra_core::typed_pdu_fields::Type3FieldGeneric> {
    let chars: Vec<u8> = name
        .trim()
        .chars()
        .take(EA_TPI_MAX_CHARS)
        .map(|c| u8::try_from(c as u32).unwrap_or(b'?'))
        .collect();
    if chars.is_empty() {
        return None;
    }
    let (mut data, mut len) = (0u128, 0usize);
    let mut put = |value: u128, bits: usize| {
        data = (data << bits) | value;
        len += bits;
    };
    put(0b000011, 6); // SS type: SS-TPI
    put(0b10001, 5); // TPI PDU type: INFORM
    put(0, 1); // SS-CLIR not invoked
    put(1, 7); // Text coding scheme: ISO 8859-1
    put(chars.len() as u128 * 8, 8); // Length of the name, in bits
    for c in &chars {
        put(*c as u128, 8);
    }
    put(0, 1); // O-bit: no optional elements
    Some(tetra_core::typed_pdu_fields::Type3FieldGeneric {
        field_id: tetra_pdus::cmce::enums::type3_elem_id::CmceType3ElemId::Facility.into_raw(),
        len,
        data,
    })
}

/// EA Station: name to send with a group call, from EA_TPI_TEXT. None (nothing sent) without it.
pub(in crate::cmce::subentities::cc_bs) fn ea_tpi_facility(
    what: &str,
    issi: u32,
) -> Option<tetra_core::typed_pdu_fields::Type3FieldGeneric> {
    let field = ea_tpi_inform(&std::env::var("EA_TPI_TEXT").ok()?)?;
    tracing::info!("CMCE: EA Station SS-TPI name in {} for talker ISSI {} ({} bits)", what, issi, field.len);
    Some(field)
}

#[cfg(test)]
mod ea_tpi_tests {
    use super::*;

    fn granted(name: &str) -> BitBuffer {
        let pdu = DTxGranted {
            call_identifier: 4,
            transmission_grant: TransmissionGrant::GrantedToOtherUser.into_raw() as u8,
            transmission_request_permission: false,
            encryption_control: false,
            reserved: false,
            notification_indicator: None,
            transmitting_party_type_identifier: Some(1),
            transmitting_party_address_ssi: Some(1000001),
            transmitting_party_extension: None,
            external_subscriber_number: None,
            facility: ea_tpi_inform(name),
            dm_ms_address: None,
            proprietary: None,
        };
        let mut sdu = BitBuffer::new_autoexpand(30);
        pdu.to_bitbuf(&mut sdu).unwrap();
        sdu.seek(0);
        sdu
    }

    #[test]
    fn inform_bits() {
        let f = ea_tpi_inform("AB").unwrap();
        assert_eq!(f.len, 44);
        assert_eq!(format!("{:044b}", f.data), "00001110001000000010001000001000001010000100");
    }

    #[test]
    fn name_limits() {
        assert!(ea_tpi_inform("  ").is_none());
        assert_eq!(ea_tpi_inform("ABCDEFGHIJKLMNOP").unwrap().len, 108);
        assert_eq!(ea_tpi_inform("\u{20ac}"), ea_tpi_inform("?"));
    }

    /// One stolen slot holds 188 bits of TM-SDU for an SSI address; the LLC and MLE headers take 7.
    #[test]
    fn longest_name_fits_one_stolen_slot() {
        assert!(granted("ABCDEFGHIJKLMNOP").get_len_remaining() + 7 <= 188);
    }

    #[test]
    fn granted_round_trip() {
        let mut sdu = granted("PRUEBA TPI");
        let pdu = DTxGranted::from_bitbuf(&mut sdu).unwrap();
        assert_eq!(pdu.transmitting_party_address_ssi, Some(1000001));
        assert_eq!(pdu.facility, ea_tpi_inform("PRUEBA TPI"));
        assert_eq!(sdu.get_len_remaining(), 0);
    }
}
'''
def one(s, old, new, what):
    if s.count(old) != 1:
        print(f"engine-tpi: ha cambiado el código de {what}", file=sys.stderr); sys.exit(1)
    return s.replace(old, new)

paths = {k: f"{base}/{k}" for k in ("pdu.rs", "procedures/setup.rs", "procedures/isi.rs")}
src = {k: open(p).read() for k, p in paths.items()}
if "ea_tpi_facility" in src["pdu.rs"]: print("engine-tpi: ya estaba"); sys.exit(0)

P = "crate::cmce::subentities::cc_bs::pdu::ea_tpi_facility"
TAIL = """            external_subscriber_number: None,
            facility: None,
"""
def tail(call): return TAIL.replace("facility: None", "facility: " + call)

h = """            transmitting_party_address_ssi: Some(source_issi as u64),
            transmitting_party_extension: None,
"""
src["pdu.rs"] = one(src["pdu.rs"], h + TAIL, h + tail('ea_tpi_facility("D-TX GRANTED", source_issi)'), "D-TX GRANTED") + FN
h = """            calling_party_address_ssi: Some(calling_party.ssi),
            calling_party_extension: None,
"""
# El primero es el D-SETUP de grupo; el de llamada individual (rx_u_setup_p2p) no se toca.
a = src["procedures/setup.rs"]
i = a.find("// 3) D-SETUP to group."); j = a.find("self.cached_setups.insert(", i)
if i < 0 or j < 0: print("engine-tpi: ha cambiado el D-SETUP de grupo", file=sys.stderr); sys.exit(1)
src["procedures/setup.rs"] = a[:i] + one(a[i:j], h + TAIL, h + tail(P + '("D-SETUP", calling_party.ssi)'), "D-SETUP local") + a[j:]
h = """            calling_party_address_ssi: Some(source_issi),
            calling_party_extension: None,
"""
src["procedures/isi.rs"] = one(src["procedures/isi.rs"], h + TAIL, h + tail(P + '("D-SETUP", source_issi)'), "D-SETUP de red")
for k, p in paths.items(): open(p, "w").write(src[k])
print("engine-tpi: nombre del que habla añadido (apagado sin EA_TPI_TEXT)")
PY
exit 0
