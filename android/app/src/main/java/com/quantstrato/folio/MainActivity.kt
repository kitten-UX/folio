package com.quantstrato.folio

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Star
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExtendedFloatingActionButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.quantstrato.folio.ui.FolioTheme

class MainActivity : ComponentActivity() {
    private val viewModel by lazy { ForumViewModel(applicationContext) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            FolioTheme {
                ForumScreen(viewModel)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ForumScreen(vm: ForumViewModel) {
    var composing by remember { mutableStateOf(false) }
    var replyTarget by remember { mutableStateOf<Event?>(null) }
    var detailTarget by remember { mutableStateOf<Event?>(null) }
    var settingsOpen by remember { mutableStateOf(false) }
    var screen by remember { mutableStateOf("feed") }
    var profileAddress by remember { mutableStateOf<String?>(null) }
    val snackbar = remember { SnackbarHostState() }

    LaunchedEffect(vm.message) {
        val text = vm.message
        if (text != null) {
            snackbar.showSnackbar(text)
            vm.clearMessage()
        }
    }

    Scaffold(
        snackbarHost = { SnackbarHost(snackbar) },
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text("折页", style = MaterialTheme.typography.titleLarge)
                        Text(
                            vm.identity.fingerprint,
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                },
                actions = {
                    Text(
                        "${vm.activeNodes} 节点",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    IconButton(onClick = vm::refresh) {
                        Icon(Icons.Default.Refresh, contentDescription = "刷新")
                    }
                    IconButton(onClick = { settingsOpen = true }) {
                        Icon(Icons.Default.Settings, contentDescription = "设置")
                    }
                },
            )
        },
        floatingActionButton = {
            if (screen == "feed") {
                ExtendedFloatingActionButton(
                    onClick = { composing = true },
                    icon = { Icon(Icons.Default.Add, contentDescription = null) },
                    text = { Text("发帖") },
                )
            }
        },
        bottomBar = {
            NavigationBar {
                NavigationBarItem(
                    selected = screen == "feed",
                    onClick = { screen = "feed" },
                    icon = { Icon(Icons.Default.Home, contentDescription = null) },
                    label = { Text("首页") },
                )
                NavigationBarItem(
                    selected = screen == "favorites",
                    onClick = { screen = "favorites" },
                    icon = { Icon(Icons.Default.Star, contentDescription = null) },
                    label = { Text("收藏") },
                )
                NavigationBarItem(
                    selected = screen == "my",
                    onClick = { screen = "my" },
                    icon = { Icon(Icons.Default.Person, contentDescription = null) },
                    label = { Text("我的") },
                )
            }
        },
    ) { padding ->
        Column(Modifier.fillMaxSize().padding(padding)) {
            if (vm.busy) {
                LinearProgressIndicator(Modifier.fillMaxWidth())
            }
            if (!vm.hasAccount) {
                Surface(
                    color = MaterialTheme.colorScheme.secondaryContainer,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(
                        "当前没有账号（仅浏览模式）：点右上角设置创建或导入账号后才能发帖。本地已缓存的帖子不会丢失。",
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSecondaryContainer,
                    )
                }
            }
            if (screen == "my") {
                MyScreen(
                    vm = vm,
                    onOpenProfile = { profileAddress = it },
                    modifier = Modifier.fillMaxSize(),
                )
            } else if (screen == "favorites") {
                FavoritesScreen(
                    vm = vm,
                    onOpen = { detailTarget = it },
                    onOpenProfile = { profileAddress = it },
                )
            } else if (vm.events.isEmpty()) {
                EmptyState(onPull = vm::refresh)
            } else {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    contentPadding = PaddingValues(16.dp),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    items(vm.events, key = { it.id }) { event ->
                        EventCard(
                            event = event,
                            isOwn = event.pubkey == vm.identity.pubkeyHex,
                            parentDeleted = event.parentEvent()?.let { vm.isDeleted(it.id) } == true,
                            onOpen = { detailTarget = event },
                            onReply = { replyTarget = event },
                            onDelete = { vm.delete(event) },
                            onOpenProfile = { profileAddress = event.address },
                            isFavorite = vm.isFavorite(event.id),
                            onFavorite = { vm.toggleFavorite(event) },
                        )
                    }
                }
            }
        }
    }

    if (composing) {
        EditorDialog(
            title = "发一条主帖",
            hint = "正文",
            withTitle = true,
            busy = vm.busy,
            onDismiss = { composing = false },
            onSend = { title, text ->
                vm.post(title, text) { composing = false }
            },
        )
    }

    val target = replyTarget
    if (target != null) {
        EditorDialog(
            title = "回复",
            hint = "回复内容",
            quote = target.content,
            busy = vm.busy,
            onDismiss = { replyTarget = null },
            onSend = { _, text ->
                vm.reply(target, text) { replyTarget = null }
            },
        )
    }

    val detail = detailTarget
    if (detail != null) {
        DetailDialog(
            event = detail,
            vm = vm,
            onDismiss = { detailTarget = null },
            onReply = {
                detailTarget = null
                replyTarget = detail
            },
        )
    }

    if (settingsOpen) {
        SettingsDialog(vm, onClose = { settingsOpen = false })
    }

    val profileTarget = profileAddress
    if (profileTarget != null) {
        ProfileDialog(
            address = profileTarget,
            vm = vm,
            onDismiss = { profileAddress = null },
        )
    }
}

@Composable
private fun FavoritesScreen(
    vm: ForumViewModel,
    onOpen: (Event) -> Unit,
    onOpenProfile: (String) -> Unit,
) {
    val favorites = vm.favoriteEvents()
    if (favorites.isEmpty()) {
        Column(
            modifier = Modifier.fillMaxSize().padding(32.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            Text("还没有收藏", style = MaterialTheme.typography.titleMedium)
            Spacer(Modifier.height(8.dp))
            Text(
                "在首页帖子下方点\"☆ 收藏\"，帖子会保存在本机（不随账号切换丢失）。",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        return
    }
    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        items(favorites, key = { it.id }) { event ->
            EventCard(
                event = event,
                isOwn = event.pubkey == vm.identity.pubkeyHex,
                parentDeleted = event.parentEvent()?.let { vm.isDeleted(it.id) } == true,
                onOpen = { onOpen(event) },
                onReply = {},
                onDelete = {},
                onOpenProfile = { onOpenProfile(event.address) },
                isFavorite = true,
                onFavorite = { vm.toggleFavorite(event) },
            )
        }
    }
}

@Composable
private fun EmptyState(onPull: () -> Unit) {
    Column(
        modifier = Modifier.fillMaxSize().padding(32.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Text("本地还没有内容", style = MaterialTheme.typography.titleMedium)
        Spacer(Modifier.height(8.dp))
        Text(
            "从中继随机拉取一批帖子，或发第一条。",
            style = MaterialTheme.typography.bodyMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Spacer(Modifier.height(16.dp))
        Button(onClick = onPull) { Text("随机拉取") }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun EventCard(
    event: Event,
    isOwn: Boolean,
    parentDeleted: Boolean,
    onOpen: () -> Unit,
    onReply: () -> Unit,
    onDelete: () -> Unit,
    onOpenProfile: () -> Unit = {},
    isFavorite: Boolean = false,
    onFavorite: () -> Unit = {},
) {
    var confirmDelete by remember { mutableStateOf(false) }
    val parent = event.parentEvent()

    Card(
        onClick = onOpen,
        modifier = Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(12.dp),
        colors = CardDefaults.cardColors(
            containerColor = MaterialTheme.colorScheme.surfaceContainerHighest,
        ),
    ) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Surface(onClick = onOpenProfile, shape = RoundedCornerShape(8.dp)) {
                    IdenticonView(event.pubkey, Modifier.size(28.dp))
                }
                Spacer(Modifier.width(8.dp))
                if (isOwn) {
                    Spacer(Modifier.width(8.dp))
                    Surface(
                        color = MaterialTheme.colorScheme.primaryContainer,
                        shape = RoundedCornerShape(8.dp),
                    ) {
                        Text(
                            "我",
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onPrimaryContainer,
                        )
                    }
                }
                Spacer(Modifier.weight(1f))
                Text(
                    timeAgo(event.createdAt),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (parent != null) {
                Spacer(Modifier.height(10.dp))
                Surface(
                    color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f),
                    shape = RoundedCornerShape(8.dp),
                ) {
                    Column(Modifier.padding(10.dp)) {
                        Text(
                            if (parentDeleted) "父帖已被作者删除" else "内嵌父帖",
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Text(
                            if (parentDeleted) "（已被删除）" else parent.content,
                            style = MaterialTheme.typography.bodyMedium,
                            maxLines = 4,
                            overflow = TextOverflow.Ellipsis,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            Spacer(Modifier.height(10.dp))
            if (event.kind == 1) {
                Text(
                    event.title().ifBlank { event.content.take(30) },
                    style = MaterialTheme.typography.titleLarge,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
            } else {
                Text(
                    event.content,
                    style = MaterialTheme.typography.bodyLarge,
                    maxLines = 4,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Spacer(Modifier.height(4.dp))
            Row {
                TextButton(onClick = onFavorite) {
                    Text(if (isFavorite) "★ 已收藏" else "☆ 收藏")
                }
                TextButton(onClick = onReply) { Text("回复") }
                if (isOwn) {
                    TextButton(onClick = { confirmDelete = true }) { Text("删除") }
                }
            }
        }
    }

    if (confirmDelete) {
        AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("删除这条内容？") },
            text = { Text("墓碑会广播给其他节点；删除只是请求，已缓存副本的节点仍可能保留。") },
            confirmButton = {
                TextButton(onClick = {
                    confirmDelete = false
                    onDelete()
                }) { Text("删除") }
            },
            dismissButton = {
                TextButton(onClick = { confirmDelete = false }) { Text("取消") }
            },
        )
    }
}

@Composable
private fun EditorDialog(
    title: String,
    hint: String,
    quote: String? = null,
    withTitle: Boolean = false,
    busy: Boolean,
    onDismiss: () -> Unit,
    onSend: (String, String) -> Unit,
) {
    var titleText by remember { mutableStateOf("") }
    var text by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
            Column {
                if (quote != null) {
                    Surface(
                        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f),
                        shape = RoundedCornerShape(8.dp),
                    ) {
                        Text(
                            quote,
                            modifier = Modifier.padding(10.dp),
                            style = MaterialTheme.typography.bodyMedium,
                            maxLines = 3,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                    Spacer(Modifier.height(12.dp))
                }
                if (withTitle) {
                    OutlinedTextField(
                        value = titleText,
                        onValueChange = { if (it.length <= 30) titleText = it },
                        label = { Text("标题（最多 30 字）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                        supportingText = { Text("${titleText.length} / 30") },
                    )
                    Spacer(Modifier.height(8.dp))
                }
                OutlinedTextField(
                    value = text,
                    onValueChange = { if (it.length <= 5000) text = it },
                    label = { Text(hint) },
                    minLines = 4,
                    maxLines = 8,
                    modifier = Modifier.fillMaxWidth(),
                    supportingText = { Text("${text.length} / 5000") },
                )
            }
        },
        confirmButton = {
            TextButton(
                onClick = { onSend(titleText, text) },
                enabled = text.isNotBlank() && (!withTitle || titleText.isNotBlank()) && !busy,
            ) { Text("发布") }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("取消") }
        },
    )
}

@Composable
private fun DetailDialog(
    event: Event,
    vm: ForumViewModel,
    onDismiss: () -> Unit,
    onReply: () -> Unit,
) {
    val parent = event.parentEvent()
    val parentDeleted = parent?.let { vm.isDeleted(it.id) } == true
    val own = event.pubkey == vm.identity.pubkeyHex
    AlertDialog(
        onDismissRequest = onDismiss,
        title = {
            Text(
                if (event.kind == 1) event.title().ifBlank { "无标题" } else "回复",
                style = MaterialTheme.typography.headlineSmall,
            )
        },
        text = {
            Column(
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState()),
            ) {
                Text(
                    event.pubkey.takeLast(8) + " · " + timeAgo(event.createdAt),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (parent != null) {
                    Spacer(Modifier.height(10.dp))
                    Surface(
                        color = MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.55f),
                        shape = RoundedCornerShape(8.dp),
                    ) {
                        Column(Modifier.padding(10.dp)) {
                            Text(
                                if (parentDeleted) "父帖已被作者删除" else "内嵌父帖",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            Text(
                                if (parentDeleted) "（已被删除）" else parent.content,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }
                Spacer(Modifier.height(12.dp))
                Text(event.content, style = MaterialTheme.typography.bodyLarge)
                if (own) {
                    Spacer(Modifier.height(12.dp))
                    TextButton(onClick = {
                        vm.delete(event)
                        onDismiss()
                    }) { Text("删除这条内容") }
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onReply) { Text("回复") }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("关闭") }
        },
    )
}

@Composable
private fun SettingsDialog(vm: ForumViewModel, onClose: () -> Unit) {
    val context = androidx.compose.ui.platform.LocalContext.current
    var relay by remember { mutableStateOf(vm.relayUrl) }
    var showMnemonic by remember { mutableStateOf(false) }
    var showImport by remember { mutableStateOf(false) }
    var showVanity by remember { mutableStateOf(false) }
    var mnemonicText by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text("设置") },
        text = {
            Column(
                Modifier
                    .fillMaxWidth()
                    .verticalScroll(rememberScrollState()),
            ) {
                OutlinedTextField(
                    value = relay,
                    onValueChange = { relay = it },
                    label = { Text("中继地址") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(8.dp))
                Text(
                    "默认公网中继：${ForumViewModel.DEFAULT_RELAY}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.height(12.dp))
                Text(
                    "在线节点：${vm.activeNodes}",
                    style = MaterialTheme.typography.bodyMedium,
                )
                Spacer(Modifier.height(12.dp))
                Text("已知中继", style = MaterialTheme.typography.titleSmall)
                if (vm.knownRelays.isEmpty()) {
                    Text(
                        "还没有发现其他中继",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                } else {
                    vm.knownRelays.forEach { url ->
                        Text(
                            url,
                            style = MaterialTheme.typography.bodySmall,
                            modifier = Modifier.padding(vertical = 3.dp),
                        )
                    }
                }
                TextButton(onClick = vm::discover, enabled = !vm.busy) {
                    Text("发现中继")
                }
                Text(
                    "设备 ID：${vm.deviceId}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                HorizontalDivider(Modifier.padding(vertical = 8.dp))
                Text("账号", style = MaterialTheme.typography.titleSmall)
                vm.accounts.forEach { account ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        IdenticonView(account.identity.pubkeyHex, Modifier.size(24.dp))
                        Spacer(Modifier.width(6.dp))
                        TextButton(
                            onClick = { vm.switchAccount(account.index) },
                            enabled = account.index != vm.activeAccountIndex && !vm.busy,
                        ) {
                            Text(
                                (if (account.index == vm.activeAccountIndex) "● " else "") +
                                    "账号 ${account.identity.fingerprint}" +
                                    if (account.index == vm.activeAccountIndex) "（当前）" else "",
                            )
                        }
                    }
                }
                Row {
                    TextButton(onClick = { vm.newAccount() }, enabled = !vm.busy) {
                        Text("新建账号")
                    }
                    TextButton(onClick = { showImport = true }, enabled = !vm.busy) {
                        Text("导入账号")
                    }
                    TextButton(onClick = { showMnemonic = true }) {
                        Text("显示助记词")
                    }
                }
                TextButton(onClick = { showVanity = true }) {
                    Text("搜索靓号")
                }
                Spacer(Modifier.height(4.dp))
                Text(
                    "身份：${vm.identity.address}",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Text(
                    "助记词与桌面端通用（BIP39 中文 + HKDF），可在两端导入同一账号；请勿泄露。",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        },
        confirmButton = {
            TextButton(onClick = {
                vm.updateRelay(relay)
                onClose()
            }) { Text("保存") }
        },
        dismissButton = {
            TextButton(onClick = onClose) { Text("关闭") }
        },
    )

    if (showMnemonic) {
        val words = vm.exportMnemonic()
        AlertDialog(
            onDismissRequest = { showMnemonic = false },
            title = { Text("当前账号助记词") },
            text = {
                Column {
                    if (words.isBlank()) {
                        Text(
                            "这个账号的种子没有对应的助记词（旧版设备直接生成），无法导出；" +
                                "新建/导入的账号都可以导出。",
                            style = MaterialTheme.typography.bodyMedium,
                        )
                    } else {
                        Text(
                            "请抄写并妥善保存，任何人拿到助记词都能控制该账号：",
                            style = MaterialTheme.typography.bodySmall,
                        )
                        Spacer(Modifier.height(8.dp))
                        Text(words, style = MaterialTheme.typography.bodyLarge)
                    }
                }
            },
            confirmButton = {
                TextButton(onClick = { showMnemonic = false }) { Text("我已保存") }
            },
            dismissButton = {
                if (words.isNotBlank()) {
                    TextButton(onClick = { copyToClipboard(context, "folio-mnemonic", words) }) {
                        Text("复制")
                    }
                }
            },
        )
    }

    if (showImport) {
        AlertDialog(
            onDismissRequest = { showImport = false },
            title = { Text("导入账号") },
            text = {
                Column {
                    Text(
                        "输入桌面端导出的 12/24 个中文助记词（空格分隔）。",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = mnemonicText,
                        onValueChange = { mnemonicText = it },
                        label = { Text("助记词") },
                        minLines = 2,
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    vm.importAccount(mnemonicText)
                    showImport = false
                    onClose()
                }) { Text("导入") }
            },
            dismissButton = {
                TextButton(onClick = { showImport = false }) { Text("取消") }
            },
        )
    }

    if (showVanity) {
        var prefix by remember { mutableStateOf("") }
        AlertDialog(
            onDismissRequest = { showVanity = false },
            title = { Text("搜索靓号") },
            text = {
                Column {
                    Text(
                        "生成新账号，直到地址以指定前缀开头。前缀越长越慢：" +
                            "2 个字符约千次，3 个字符约数万次（每次都是完整的 BIP39 账号，可导出助记词）。",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.height(8.dp))
                    OutlinedTextField(
                        value = prefix,
                        onValueChange = { prefix = it.filter { c -> c.isLetterOrDigit() }.lowercase() },
                        label = { Text("地址前缀（a-z、2-7）") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    if (vm.vanitySearching) {
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "搜索中…已尝试 ${vm.vanityTries} 次",
                            style = MaterialTheme.typography.bodySmall,
                        )
                    }
                }
            },
            confirmButton = {
                if (vm.vanitySearching) {
                    TextButton(onClick = { vm.cancelVanity() }) { Text("取消搜索") }
                } else {
                    TextButton(
                        onClick = { vm.searchVanity(prefix) },
                        enabled = prefix.trim().length >= 2,
                    ) { Text("开始搜索") }
                }
            },
            dismissButton = {
                TextButton(onClick = { showVanity = false }) { Text("关闭") }
            },
        )
    }
}

private fun copyToClipboard(context: android.content.Context, label: String, text: String) {
    try {
        val clipboard = context.getSystemService(
            android.content.Context.CLIPBOARD_SERVICE,
        ) as android.content.ClipboardManager
        clipboard.setPrimaryClip(android.content.ClipData.newPlainText(label, text))
    } catch (_: Exception) {
    }
}

private fun timeAgo(timestamp: Long): String {    val seconds = (System.currentTimeMillis() / 1000L - timestamp).coerceAtLeast(0)
    return when {
        seconds < 60 -> "刚刚"
        seconds < 3600 -> "${seconds / 60} 分钟前"
        seconds < 86400 -> "${seconds / 3600} 小时前"
        seconds < 604800 -> "${seconds / 86400} 天前"
        else -> "${seconds / 604800} 周前"
    }
}
