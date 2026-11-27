package com.quantstrato.folio

import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import java.security.MessageDigest

data class IdenticonPalette(val background: Color, val foreground: Color, val accent: Color)

fun identiconPalette(pubkeyHex: String): IdenticonPalette {
    val digest = MessageDigest.getInstance("SHA-256").digest(hexToBytes(pubkeyHex) ?: ByteArray(0))
    val hue = (((digest[0].toInt() and 0xff) shl 8) or (digest[1].toInt() and 0xff)) % 360
    val foreground = Color.hsl(hue.toFloat(), 0.58f, 0.42f)
    val accent = Color.hsl(((hue + 28) % 360).toFloat(), 0.52f, 0.58f)
    val background = Color.hsl(((hue + 180) % 360).toFloat(), 0.18f, 0.94f)
    return IdenticonPalette(background, foreground, accent)
}

@Composable
fun IdenticonView(pubkeyHex: String, modifier: Modifier = Modifier) {
    val digest = MessageDigest.getInstance("SHA-256").digest(hexToBytes(pubkeyHex) ?: ByteArray(0))
    val palette = identiconPalette(pubkeyHex)
    Canvas(modifier = modifier) {
        val cells = 5
        val cellSize = size.width / cells
        drawRect(palette.background, size = size)
        var bit = 0
        for (row in 0 until cells) {
            for (col in 0 until 3) {
                val byte = digest[2 + bit / 8].toInt() and 0xff
                if ((byte shr (bit % 8)) and 1 == 1) {
                    val color = if ((row + col) % 2 == 0) palette.foreground else palette.accent
                    val x = col * cellSize
                    val y = row * cellSize
                    drawRect(color, Offset(x, y), Size(cellSize, cellSize))
                    val mirroredX = (cells - col - 1) * cellSize
                    drawRect(color, Offset(mirroredX, y), Size(cellSize, cellSize))
                }
                bit += 1
            }
        }
    }
}
