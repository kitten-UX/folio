package com.quantstrato.folio

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

@Composable
fun MyScreen(
    vm: ForumViewModel,
    onOpenProfile: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val ownEvents = vm.events
    val ownCount = vm.events.count { it.pubkey == vm.identity.pubkeyHex }
    Column(
        modifier = modifier
            .fillMaxWidth()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
            colors = CardDefaults.cardColors(
                containerColor = MaterialTheme.colorScheme.surfaceContainerHighest,
            ),
        ) {
            Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                IdenticonView(
                    vm.identity.pubkeyHex,
                    Modifier.size(72.dp),
                )
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(
                        if (!vm.hasAccount) {
                            "未创建账号（浏览模式）"
                        } else {
                            vm.profileOf(vm.identity.pubkeyHex).name.ifBlank {
                                "账号 ${vm.identity.fingerprint}"
                            }
                        },
                        style = MaterialTheme.typography.titleMedium,
                    )
                    Text(
                        vm.identity.address,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        "${ownCount} 条自己的 · ${vm.events.size} 条本地内容 · ${vm.featured.size} 条置顶",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                TextButton(onClick = { onOpenProfile(vm.identity.address) }) { Text("主页") }
            }
        }

        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
        ) {
            Column(Modifier.padding(16.dp)) {
                Text("个人资料", style = MaterialTheme.typography.titleMedium)
                Text(
                    "资料以 kind 6 事件广播，桌面端主页同步显示。",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(8.dp))
                ProfileEditor(vm)
            }
        }

        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
        ) {
            Column(Modifier.padding(16.dp)) {
                Text("头像工坊", style = MaterialTheme.typography.titleMedium)
                Text(
                    "头像由公钥确定性生成，这里预览不同尺寸。",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(12.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                    IdenticonView(vm.identity.pubkeyHex, Modifier.size(32.dp))
                    IdenticonView(vm.identity.pubkeyHex, Modifier.size(48.dp))
                    IdenticonView(vm.identity.pubkeyHex, Modifier.size(72.dp))
                }
            }
        }

        Card(
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(16.dp),
        ) {
            Column(Modifier.padding(16.dp)) {
                Text("保护服务", style = MaterialTheme.typography.titleMedium)
                Text(
                    "发帖保护请求会发送到下面第一个可用服务器。",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(8.dp))
                if (vm.protectServers.isEmpty()) {
                    Text(
                        "默认：56.10.14.116:7700",
                        style = MaterialTheme.typography.bodySmall,
                    )
                } else {
                    vm.protectServers.forEach { server ->
                        Text(
                            "${server.host}:${server.port}${if (server.key.isNotBlank()) " · 带密钥" else ""}",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
                Spacer(Modifier.height(8.dp))
                ProtectServerEditor(vm)
            }
        }

        Text("本地帖子", style = MaterialTheme.typography.titleMedium)
        if (ownEvents.isEmpty()) {
            Text(
                "本地还没有内容；先发布或拉取。",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        } else {
            ownEvents.forEach { event ->
                PostCardCompact(
                    event = event,
                    isOwn = event.pubkey == vm.identity.pubkeyHex,
                    featured = vm.isFeatured(event.id),
                    onFeature = { vm.feature(event) },
                    onProtect = { vm.protect(event) },
                    onOpenProfile = { onOpenProfile(event.address) },
                )
            }
        }
    }
}

@Composable
private fun ProfileEditor(vm: ForumViewModel) {
    val existing = vm.profileOf(vm.identity.pubkeyHex)
    var name by remember { mutableStateOf(existing.name) }
    var about by remember { mutableStateOf(existing.about) }
    var avatar by remember { mutableStateOf(existing.avatar) }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedTextField(
            value = name,
            onValueChange = { if (it.length <= 64) name = it },
            label = { Text("昵称（1-64 字）") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = about,
            onValueChange = { if (it.length <= 500) about = it },
            label = { Text("简介（最多 500 字）") },
            minLines = 2,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = avatar,
            onValueChange = { avatar = it },
            label = { Text("头像图片 URL（可留空）") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Button(
            onClick = { vm.publishProfile(name, about, avatar) },
            enabled = !vm.busy && name.isNotBlank(),
        ) { Text("发布资料") }
    }
}

@Composable
private fun PostCardCompact(
    event: Event,
    isOwn: Boolean,
    featured: Boolean,
    onFeature: () -> Unit,
    onProtect: () -> Unit,
    onOpenProfile: () -> Unit,
) {
    Card(
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(12.dp),
        colors = CardDefaults.cardColors(
            containerColor = MaterialTheme.colorScheme.surfaceContainerHighest,
        ),
    ) {
        Column(Modifier.padding(12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                IdenticonView(event.pubkey, Modifier.size(28.dp))
                Spacer(Modifier.width(8.dp))
                TextButton(onClick = onOpenProfile) { Text(event.pubkey.takeLast(8)) }
                if (featured) {
                    Surface(
                        color = MaterialTheme.colorScheme.secondaryContainer,
                        shape = RoundedCornerShape(8.dp),
                    ) {
                        Text(
                            "置顶",
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSecondaryContainer,
                        )
                    }
                }
            }
            Text(
                event.title().ifBlank { event.content.take(30) },
                style = MaterialTheme.typography.titleMedium,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            Row {
                if (isOwn) {
                    TextButton(onClick = onFeature) {
                        Text(if (featured) "取消置顶" else "置顶")
                    }
                }
                TextButton(onClick = onProtect) { Text("保护") }
            }
        }
    }
}

@Composable
private fun ProtectServerEditor(vm: ForumViewModel) {
    var host by remember { mutableStateOf("") }
    var port by remember { mutableStateOf("7700") }
    var key by remember { mutableStateOf("") }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        OutlinedTextField(
            value = host,
            onValueChange = { host = it },
            label = { Text("服务器地址") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = port,
            onValueChange = { port = it.filter(Char::isDigit) },
            label = { Text("端口") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = key,
            onValueChange = { key = it },
            label = { Text("密钥（可留空）") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Button(
            onClick = {
                val serverHost = host.trim()
                val serverPort = port.toIntOrNull() ?: 7700
                if (serverHost.isEmpty()) return@Button
                val next = vm.protectServers + ProtectServer(serverHost, serverPort, key.trim())
                vm.saveProtectServers(next)
                host = ""
                port = "7700"
                key = ""
            },
            enabled = host.isNotBlank(),
        ) { Text("添加服务器") }
    }
}

@Composable
fun ProfileDialog(
    address: String,
    vm: ForumViewModel,
    onDismiss: () -> Unit,
) {
    val pubkeyHex = hex(pubkeyFromAddress(address) ?: ByteArray(0))
    val events = vm.events.filter { it.pubkey == pubkeyHex }
    val own = pubkeyHex == vm.identity.pubkeyHex
    val profile = vm.profileOf(pubkeyHex)
    var note by remember(address) { mutableStateOf(vm.getNote(address)) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("个人主页") },
        text = {
            Column(
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState()),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    IdenticonView(pubkeyHex, Modifier.size(72.dp))
                    Spacer(Modifier.width(12.dp))
                    Column {
                        Text(
                            profile.name.ifBlank { address.takeLast(16) },
                            style = MaterialTheme.typography.titleMedium,
                        )
                        if (profile.about.isNotBlank()) {
                            Text(
                                profile.about,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        Text(
                            address,
                            style = MaterialTheme.typography.bodySmall,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Text(
                            if (own) "这是你自己的主页" else if (vm.isFollowing(address)) "已关注" else "未关注",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                Spacer(Modifier.height(12.dp))
                OutlinedTextField(
                    value = note,
                    onValueChange = { note = it },
                    label = { Text("备注") },
                    modifier = Modifier.fillMaxWidth(),
                )
                TextButton(onClick = { vm.setNote(address, note) }) { Text("保存备注") }
                Spacer(Modifier.height(8.dp))
                Text("头像尺寸", style = MaterialTheme.typography.titleSmall)
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    IdenticonView(pubkeyHex, Modifier.size(24.dp))
                    IdenticonView(pubkeyHex, Modifier.size(48.dp))
                    IdenticonView(pubkeyHex, Modifier.size(72.dp))
                }
                Spacer(Modifier.height(12.dp))
                HorizontalDivider()
                Spacer(Modifier.height(8.dp))
                Text("内容", style = MaterialTheme.typography.titleSmall)
                if (events.isEmpty()) {
                    Text(
                        "本地还没有这个人的内容；先随机拉取。",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    events.forEach { event ->
                        Text(
                            event.title().ifBlank { event.content.take(30) },
                            style = MaterialTheme.typography.bodyMedium,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = {
                if (vm.isFollowing(address)) vm.unfollow(address) else vm.follow(address)
            }) {
                Text(if (vm.isFollowing(address)) "取消关注" else "关注")
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("关闭") }
        },
    )
}
