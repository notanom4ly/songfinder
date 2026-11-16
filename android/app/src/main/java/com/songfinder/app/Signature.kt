package com.songfinder.app

import java.io.ByteArrayOutputStream
import java.util.Base64
import java.util.zip.CRC32
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.ln
import kotlin.math.max
import kotlin.math.sin

/**
 * Shazam audio signature (port of songfinder.py, which follows the open-source SongRec project).
 * Input: 16 kHz mono 16-bit PCM.
 */
class Signature {
    private class Peak(val pass: Int, val magnitude: Int, val bin: Int)

    private val samples = DoubleArray(2048)
    private var samplesPos = 0
    private val fftOut = Array(256) { DoubleArray(1025) }
    private var fftPos = 0
    private val spread = Array(256) { DoubleArray(1025) }
    private var spreadPos = 0
    private var spreadWritten = 0
    private val bands = sortedMapOf<Int, MutableList<Peak>>()
    var numberSamples = 0
        private set

    private val re = DoubleArray(2048)
    private val im = DoubleArray(2048)

    fun feed(pcm: ShortArray) {
        val n = pcm.size - pcm.size % 128
        var i = 0
        while (i < n) {
            for (k in 0 until 128) samples[samplesPos + k] = pcm[i + k].toDouble()
            samplesPos = (samplesPos + 128) % 2048
            doFft()
            doSpread()
            if (spreadWritten >= 46) recognize()
            i += 128
        }
        numberSamples += n
    }

    private fun doFft() {
        for (k in 0 until 2048) {
            re[k] = samples[(samplesPos + k) % 2048] * HANNING[k]
            im[k] = 0.0
        }
        fft(re, im)
        val out = fftOut[fftPos]
        for (k in 0..1024) {
            val m = (re[k] * re[k] + im[k] * im[k]) / (1 shl 17)
            out[k] = max(m, 1e-10)
        }
        fftPos = (fftPos + 1) % 256
    }

    private fun doSpread() {
        val last = fftOut[(fftPos - 1 + 256) % 256]
        val s = spread[spreadPos]
        // compute into temp because spread[spreadPos] may be read via the "former" offsets? (no: offsets are 1,3,6)
        for (p in 0..1024) {
            s[p] = if (p < 1023) max(max(last[p], last[p + 1]), last[p + 2]) else last[p]
        }
        for (p in 0..1024) {
            var m = s[p]
            for (off in FORMER) {
                val f = spread[(spreadPos - off + 256) % 256]
                if (f[p] < m) f[p] = m
                m = f[p]
            }
        }
        spreadPos = (spreadPos + 1) % 256
        spreadWritten++
    }

    private fun recognize() {
        val f46 = fftOut[(fftPos - 46 + 256) % 256]
        val f49 = spread[(spreadPos - 49 + 256) % 256]
        val fftNumber = spreadWritten - 46
        for (b in 10 until 1015) {
            val v = f46[b]
            if (v < 1.0 / 64 || v < f49[b - 1]) continue
            var nmax = 0.0
            for (o in NEIGHBORS) nmax = max(nmax, f49[b + o])
            if (v <= nmax) continue
            var omax = nmax
            for (o in OTHER) omax = max(omax, spread[((spreadPos + o) % 256 + 256) % 256][b - 1])
            if (v <= omax) continue
            val mag = ln(max(1.0 / 64, v)) * 1477.3 + 6144
            val before = ln(max(1.0 / 64, f46[b - 1])) * 1477.3 + 6144
            val after = ln(max(1.0 / 64, f46[b + 1])) * 1477.3 + 6144
            val var1 = mag * 2 - before - after
            if (var1 <= 0) continue
            val var2 = (after - before) * 32 / var1
            val corrected = b * 64 + var2
            val hz = corrected * (16000.0 / 2 / 1024 / 64)
            val band = when {
                hz < 250 -> continue
                hz < 520 -> 0
                hz < 1450 -> 1
                hz < 3500 -> 2
                hz <= 5500 -> 3
                else -> continue
            }
            bands.getOrPut(band) { mutableListOf() }.add(Peak(fftNumber, mag.toInt(), corrected.toInt()))
        }
    }

    fun encode(): ByteArray {
        val contents = ByteArrayOutputStream()
        for ((band, peaks) in bands) {
            val pb = ByteArrayOutputStream()
            var last = 0
            for (p in peaks) {
                if (p.pass - last >= 255) {
                    pb.write(0xff); pb.write(le32(p.pass)); last = p.pass
                }
                pb.write(p.pass - last)
                pb.write(le16(p.magnitude)); pb.write(le16(p.bin))
                last = p.pass
            }
            val bytes = pb.toByteArray()
            contents.write(le32(0x60030040 + band))
            contents.write(le32(bytes.size))
            contents.write(bytes)
            repeat((4 - bytes.size % 4) % 4) { contents.write(0) }
        }
        val c = contents.toByteArray()
        val size = c.size + 8
        fun header(crc: Long): ByteArray {
            val fields = longArrayOf(0xCAFE2580L, crc, size.toLong(), 0x94119C00L, 0, 0, 0, (3L shl 27), 0, 0,
                (numberSamples + 16000 * 0.24).toLong(), ((15L shl 19) + 0x40000))
            val o = ByteArrayOutputStream()
            for (f in fields) o.write(le32(f.toInt()))
            return o.toByteArray()
        }
        val body = ByteArrayOutputStream().apply {
            write(le32(0x40000000)); write(le32(size)); write(c)
        }.toByteArray()
        val crc = CRC32().apply {
            val h = header(0)
            update(h, 8, h.size - 8); update(body)
        }.value
        return header(crc) + body
    }

    fun uri(): String = "data:audio/vnd.shazam.sig;base64," + Base64.getEncoder().encodeToString(encode())
    fun sampleMs(): Int = (numberSamples / 16000.0 * 1000).toInt()

    companion object {
        private val FORMER = intArrayOf(1, 3, 6)
        private val NEIGHBORS = intArrayOf(-10, -7, -4, -3, 1, 2, 5, 8)
        private val OTHER = intArrayOf(-53, -45, 165, 172, 179, 186, 193, 200, 214, 221, 228, 235, 242, 249)
        private val HANNING = DoubleArray(2048) { 0.5 - 0.5 * cos(2 * PI * (it + 1) / 2049) }
        private val COS = DoubleArray(1024) { cos(-2 * PI * it / 2048) }
        private val SIN = DoubleArray(1024) { sin(-2 * PI * it / 2048) }
        private val REV = IntArray(2048) { Integer.reverse(it) ushr (32 - 11) }

        private fun le32(v: Int) = byteArrayOf(v.toByte(), (v shr 8).toByte(), (v shr 16).toByte(), (v shr 24).toByte())
        private fun le16(v: Int) = byteArrayOf(v.toByte(), (v shr 8).toByte())

        /** In-place iterative radix-2 FFT, n = 2048. */
        private fun fft(re: DoubleArray, im: DoubleArray) {
            val n = 2048
            for (i in 0 until n) {
                val j = REV[i]
                if (j > i) {
                    var t = re[i]; re[i] = re[j]; re[j] = t
                    t = im[i]; im[i] = im[j]; im[j] = t
                }
            }
            var len = 2
            while (len <= n) {
                val half = len / 2
                val step = n / len
                var i = 0
                while (i < n) {
                    for (k in 0 until half) {
                        val wr = COS[k * step]; val wi = SIN[k * step]
                        val a = i + k; val b = a + half
                        val xr = re[b] * wr - im[b] * wi
                        val xi = re[b] * wi + im[b] * wr
                        re[b] = re[a] - xr; im[b] = im[a] - xi
                        re[a] += xr; im[a] += xi
                    }
                    i += len
                }
                len *= 2
            }
        }

        fun fromPcm(pcm: ShortArray): Signature = Signature().apply { feed(pcm) }
    }
}
