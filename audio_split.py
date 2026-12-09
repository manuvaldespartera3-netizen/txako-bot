"""
Parte un audio OGG/Opus de Telegram en trozos de unos segundos, sin ffmpeg.
Así Whisper no se salta partes de los audios largos.
Si algo falla, devuelve el audio entero (como antes).
"""
import struct

def _crc_table():
    tabla = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ 0x04C11DB7) if (r & 0x80000000) else (r << 1)
            r &= 0xFFFFFFFF
        tabla.append(r)
    return tabla

_TABLA = _crc_table()

def _crc(datos: bytes) -> int:
    c = 0
    for b in datos:
        c = ((c << 8) & 0xFFFFFFFF) ^ _TABLA[((c >> 24) ^ b) & 0xFF]
    return c

def _paginas(datos: bytes):
    """Devuelve lista de dicts: tipo, granule, serial, cuerpo(segs+payload)."""
    pos, out = 0, []
    while pos + 27 <= len(datos):
        if datos[pos:pos + 4] != b"OggS":
            raise ValueError("no es OGG")
        tipo = datos[pos + 5]
        granule = struct.unpack("<q", datos[pos + 6:pos + 14])[0]
        serial = struct.unpack("<I", datos[pos + 14:pos + 18])[0]
        nseg = datos[pos + 26]
        tabla = datos[pos + 27:pos + 27 + nseg]
        largo = sum(tabla)
        ini = pos + 27 + nseg
        payload = datos[ini:ini + largo]
        out.append({"tipo": tipo, "granule": granule, "serial": serial,
                    "tabla": bytes(tabla), "payload": payload})
        pos = ini + largo
    return out

def _montar(p, seq, tipo, granule) -> bytes:
    cab = bytearray(b"OggS" + bytes([0, tipo]) + struct.pack("<q", granule) +
                    struct.pack("<I", p["serial"]) + struct.pack("<I", seq) +
                    b"\x00\x00\x00\x00" + bytes([len(p["tabla"])]) + p["tabla"])
    pagina = bytes(cab) + p["payload"]
    crc = _crc(pagina)
    return pagina[:22] + struct.pack("<I", crc) + pagina[26:]

def partir_ogg(datos: bytes, segundos: int = 18, rate: int = 48000):
    """Lista de trozos (bytes). Si no se puede partir, [datos]."""
    try:
        pags = _paginas(datos)
        if len(pags) < 4:
            return [datos]
        cabeceras, audio = pags[:2], pags[2:]
        total = max((p["granule"] for p in audio), default=0)
        if total < (segundos * 1.5) * rate:
            return [datos]

        grupos, actual, objetivo = [], [], segundos * rate
        for p in audio:
            actual.append(p)
            if p["granule"] >= objetivo:
                grupos.append(actual)
                actual = []
                objetivo = p["granule"] + segundos * rate
        if actual:
            grupos.append(actual)
        # un trozo no puede empezar con una página "continuada"
        for i in range(1, len(grupos)):
            while grupos[i] and (grupos[i][0]["tipo"] & 1):
                grupos[i - 1].append(grupos[i].pop(0))
        grupos = [g for g in grupos if g]
        # trozo final muy corto: se pega al anterior
        if len(grupos) > 1 and (grupos[-1][-1]["granule"] - grupos[-2][-1]["granule"]) < 3 * rate:
            grupos[-2].extend(grupos.pop())

        preskip = struct.unpack("<H", cabeceras[0]["payload"][10:12])[0]
        trozos, base = [], 0
        for g in grupos:
            partes = [_montar(cabeceras[0], 0, 2, 0), _montar(cabeceras[1], 1, 0, 0)]
            seq = 2
            for i, p in enumerate(g):
                tipo = 0
                if i == len(g) - 1:
                    tipo = 4
                gr = p["granule"]
                if gr >= 0:
                    gr = max(gr - base, 0) + preskip
                partes.append(_montar(p, seq, tipo | (p["tipo"] & 1 if i else 0), gr))
                seq += 1
            base = g[-1]["granule"] if g[-1]["granule"] >= 0 else base
            trozos.append(b"".join(partes))
        return trozos or [datos]
    except Exception:
        return [datos]
