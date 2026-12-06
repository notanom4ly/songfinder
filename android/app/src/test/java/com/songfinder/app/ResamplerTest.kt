package com.songfinder.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.sin
import kotlin.math.sqrt

class ResamplerTest {
    private fun run(rate: Int, freq: Double, seconds: Double): ShortArray {
        val r = AudioDecoder.Resampler(rate)
        val n = (rate * seconds).toInt()
        for (i in 0 until n) r.push((10000 * sin(2 * PI * freq * i / rate)).toFloat())
        return r.finish()
    }

    private fun rms(x: ShortArray, from: Int) = sqrt(x.drop(from).map { it.toDouble() * it }.average())

    @Test
    fun lengthAndPassband() {
        for (rate in intArrayOf(44100, 48000, 22050, 16000)) {
            val out = run(rate, 1000.0, 10.0)
            assertEquals(160000.0, out.size.toDouble(), 3.0)
            // 1 kHz sine keeps its level (10000 peak -> ~7071 rms)
            val level = rms(out, 1000)
            assertTrue("rate $rate rms $level", level in 6800.0..7300.0)
            // zero crossings ≈ 2 per period
            var zc = 0
            for (i in 1001 until out.size) if ((out[i - 1] < 0) != (out[i] < 0)) zc++
            assertEquals(2000.0 * (out.size - 1001) / 16000.0, zc.toDouble(), 20.0)
        }
    }

    @Test
    fun aliasingSuppressed() {
        // 12 kHz cannot exist at 16 kHz; it must be filtered out, not folded down to 4 kHz
        val out = run(48000, 12000.0, 5.0)
        assertTrue("alias rms ${rms(out, 1000)}", rms(out, 1000) < 150)
    }

    @Test
    fun longScanStaysSmall() {
        val r = AudioDecoder.Resampler(48000)
        repeat(48000 * 60 * 15) { r.push(((it % 200) - 100).toFloat()) }  // 15 minutes
        assertEquals(16000 * 60 * 15.0, r.finish().size.toDouble(), 3.0)
    }
}
