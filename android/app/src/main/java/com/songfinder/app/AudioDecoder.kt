package com.songfinder.app

import android.media.AudioFormat
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import java.nio.ByteOrder

/** Decodes a piece of audio (file or http URL) to 16 kHz mono 16-bit PCM. */
object AudioDecoder {
    private const val TARGET_RATE = 16000

    fun decode(source: String, headers: Map<String, String>?, startSec: Double, durationSec: Double): ShortArray {
        val ex = MediaExtractor()
        try {
            if (source.startsWith("http")) ex.setDataSource(source, headers ?: emptyMap())
            else ex.setDataSource(source)
            var track = -1
            for (i in 0 until ex.trackCount) {
                val mime = ex.getTrackFormat(i).getString(MediaFormat.KEY_MIME) ?: ""
                if (mime.startsWith("audio/")) { track = i; break }
            }
            require(track >= 0) { "no audio track" }
            ex.selectTrack(track)
            val fmt = ex.getTrackFormat(track)
            val startUs = (startSec * 1_000_000).toLong()
            val endUs = startUs + (durationSec * 1_000_000).toLong()
            if (startUs > 0) ex.seekTo(startUs, MediaExtractor.SEEK_TO_PREVIOUS_SYNC)

            val codec = MediaCodec.createDecoderByType(fmt.getString(MediaFormat.KEY_MIME)!!)
            codec.configure(fmt, null, null, 0)
            codec.start()
            var rate = fmt.getInteger(MediaFormat.KEY_SAMPLE_RATE)
            var channels = fmt.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
            var floatPcm = false
            var rs: Resampler? = null
            val info = MediaCodec.BufferInfo()
            var inputDone = false
            var outputDone = false
            val deadline = System.currentTimeMillis() + 600_000
            try {
                while (!outputDone && System.currentTimeMillis() < deadline) {
                    if (!inputDone) {
                        val idx = codec.dequeueInputBuffer(10_000)
                        if (idx >= 0) {
                            val buf = codec.getInputBuffer(idx)!!
                            val n = ex.readSampleData(buf, 0)
                            if (n < 0 || ex.sampleTime > endUs + 500_000) {
                                codec.queueInputBuffer(idx, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                                inputDone = true
                            } else {
                                codec.queueInputBuffer(idx, 0, n, ex.sampleTime, 0)
                                ex.advance()
                            }
                        }
                    }
                    val o = codec.dequeueOutputBuffer(info, 10_000)
                    if (o == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                        val of = codec.outputFormat
                        rate = of.getInteger(MediaFormat.KEY_SAMPLE_RATE)
                        channels = of.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
                        floatPcm = of.containsKey(MediaFormat.KEY_PCM_ENCODING) &&
                            of.getInteger(MediaFormat.KEY_PCM_ENCODING) == AudioFormat.ENCODING_PCM_FLOAT
                    } else if (o >= 0) {
                        if (info.size > 0) {
                            val buf = codec.getOutputBuffer(o)!!.order(ByteOrder.nativeOrder())
                            buf.position(info.offset); buf.limit(info.offset + info.size)
                            val frames = if (floatPcm) info.size / 4 / channels else info.size / 2 / channels
                            val t0 = info.presentationTimeUs
                            val r = rs ?: Resampler(rate).also { rs = it }
                            for (f in 0 until frames) {
                                var sum = 0f
                                for (c in 0 until channels) sum += if (floatPcm) buf.float * 32767f else buf.short.toFloat()
                                val tUs = t0 + f * 1_000_000L / rate
                                if (tUs >= startUs && tUs < endUs) r.push(sum / channels)
                            }
                            if (t0 > endUs) outputDone = true
                        }
                        codec.releaseOutputBuffer(o, false)
                        if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) outputDone = true
                    }
                }
            } finally {
                runCatching { codec.stop() }
                codec.release()
            }
            return rs?.finish() ?: ShortArray(0)
        } finally {
            ex.release()
        }
    }

    /**
     * Streaming low-pass + linear resampler to 16 kHz. Keeps only a small input buffer,
     * so even 15-minute scans need just ~30 MB (the 16 kHz output).
     */
    internal class Resampler(rate: Int) {
        private val step = rate.toDouble() / TARGET_RATE
        private val h: FloatArray
        private val half: Int
        private var buf = FloatArray(1 shl 16)
        private var n = 0
        private var base = 0L
        private var outIdx = 0L
        private var out = ShortArray(TARGET_RATE * 30)
        private var outN = 0

        init {
            if (rate > TARGET_RATE) {
                val taps = 63
                val fc = 7400.0 / rate
                val d = DoubleArray(taps) { i ->
                    val m = i - (taps - 1) / 2.0
                    val sinc = if (m == 0.0) 2 * fc else Math.sin(2 * Math.PI * fc * m) / (Math.PI * m)
                    sinc * (0.54 - 0.46 * Math.cos(2 * Math.PI * i / (taps - 1)))
                }
                val sum = d.sum()
                h = FloatArray(taps) { (d[it] / sum).toFloat() }
            } else {
                h = floatArrayOf(1f)
            }
            half = h.size / 2
        }

        fun push(v: Float) {
            if (n == buf.size) {
                compact()
                if (n == buf.size) buf = buf.copyOf(buf.size * 2)
            }
            buf[n++] = v
            drain(false)
        }

        fun finish(): ShortArray {
            drain(true)
            return out.copyOf(outN)
        }

        private fun filtered(abs: Long): Float {
            var acc = 0f
            val first = abs - half - base
            for (k in h.indices) {
                val i = first + k
                if (i >= 0 && i < n) acc += buf[i.toInt()] * h[k]
            }
            return acc
        }

        private fun drain(final: Boolean) {
            while (true) {
                val p = outIdx * step
                val a = p.toLong()
                if (!final && a + 1 + half >= base + n) return
                if (final && a >= base + n) return
                val fa = filtered(a)
                val fb = filtered(a + 1)
                val v = fa + (fb - fa) * (p - a).toFloat()
                if (outN == out.size) out = out.copyOf(out.size * 2)
                out[outN++] = v.coerceIn(-32768f, 32767f).toInt().toShort()
                outIdx++
            }
        }

        private fun compact() {
            val keepFrom = (outIdx * step).toLong() - half - 2
            val drop = (keepFrom - base).coerceIn(0L, n.toLong()).toInt()
            if (drop > 0) {
                System.arraycopy(buf, drop, buf, 0, n - drop)
                n -= drop
                base += drop
            }
        }
    }
}
