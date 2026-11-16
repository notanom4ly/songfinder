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
            val mono = FloatArrayBuilder()
            val info = MediaCodec.BufferInfo()
            var inputDone = false
            var outputDone = false
            val deadline = System.currentTimeMillis() + 120_000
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
                            for (f in 0 until frames) {
                                var sum = 0f
                                for (c in 0 until channels) sum += if (floatPcm) buf.float * 32767f else buf.short.toFloat()
                                val tUs = t0 + f * 1_000_000L / rate
                                if (tUs >= startUs && tUs < endUs) mono.add(sum / channels)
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
            return resample(mono.toArray(), rate)
        } finally {
            ex.release()
        }
    }

    private fun resample(x: FloatArray, rate: Int): ShortArray {
        if (x.isEmpty()) return ShortArray(0)
        // windowed-sinc low-pass at 7.4 kHz before downsampling (anti-aliasing)
        val src = if (rate > TARGET_RATE) {
            val taps = 63
            val fc = 7400.0 / rate
            val h = DoubleArray(taps) { i ->
                val m = i - (taps - 1) / 2.0
                val sinc = if (m == 0.0) 2 * fc else Math.sin(2 * Math.PI * fc * m) / (Math.PI * m)
                sinc * (0.54 - 0.46 * Math.cos(2 * Math.PI * i / (taps - 1)))
            }
            val sum = h.sum()
            val hf = FloatArray(taps) { (h[it] / sum).toFloat() }
            val half = taps / 2
            FloatArray(x.size) { i ->
                var acc = 0f
                for (k in 0 until taps) {
                    val j = i + k - half
                    if (j >= 0 && j < x.size) acc += x[j] * hf[k]
                }
                acc
            }
        } else x
        val n = (src.size.toLong() * TARGET_RATE / rate).toInt()
        val out = ShortArray(n)
        val step = rate.toDouble() / TARGET_RATE
        for (i in 0 until n) {
            val p = i * step
            val a = p.toInt()
            val b = minOf(a + 1, src.size - 1)
            val v = src[a] + (src[b] - src[a]) * (p - a).toFloat()
            out[i] = v.coerceIn(-32768f, 32767f).toInt().toShort()
        }
        return out
    }

    private class FloatArrayBuilder {
        private var a = FloatArray(16000 * 16)
        private var n = 0
        fun add(v: Float) {
            if (n == a.size) a = a.copyOf(a.size * 2)
            a[n++] = v
        }
        fun toArray(): FloatArray = a.copyOf(n)
    }
}
