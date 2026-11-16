package com.songfinder.app

import org.junit.Assert.assertEquals
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class SignatureTest {
    @Test
    fun matchesPythonImplementation() {
        val raw = javaClass.getResourceAsStream("/snippet.pcm")!!.readBytes()
        val expected = javaClass.getResourceAsStream("/snippet.sig")!!.readBytes()
        val sb = ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
        val pcm = ShortArray(sb.remaining()).also { sb.get(it) }
        val actual = Signature.fromPcm(pcm).encode()
        var diff = 0
        for (i in 0 until minOf(actual.size, expected.size)) if (actual[i] != expected[i]) diff++
        println("kotlin=${actual.size} python=${expected.size} differing bytes=$diff")
        assertEquals(expected.size, actual.size)
        assertEquals(0, diff)
    }
}
