package com.example.myapplication.ui.feature.im

import android.graphics.Bitmap
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.InsertDriveFile
import androidx.compose.material.icons.automirrored.outlined.Reply
import androidx.compose.material.icons.automirrored.outlined.Undo
import androidx.compose.material.icons.outlined.AccountTree
import androidx.compose.material.icons.outlined.AutoStories
import androidx.compose.material.icons.outlined.BrokenImage
import androidx.compose.material.icons.outlined.ContentCopy
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.example.myapplication.data.im.ImImageDecoder
import com.example.myapplication.data.im.ImRepository
import com.example.myapplication.data.im.ImTimeHelper
import com.example.myapplication.data.remote.ApiResult
import com.example.myapplication.data.remote.dto.ImFilePayload
import com.example.myapplication.data.remote.dto.ImImagePayload
import com.example.myapplication.data.remote.dto.ImLibraryCardPayload
import com.example.myapplication.data.remote.dto.ImMessageDto
import com.example.myapplication.data.remote.dto.ImNodeCardPayload
import com.example.myapplication.data.remote.dto.ImReplyPreviewDto
import com.example.myapplication.ui.components.AppCircularProgress
import com.example.myapplication.ui.components.SubjectChipsRow
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/**
 * 单条消息渲染行（覆盖撤回态与 5 类消息：text / image / file / library_card / node_card）。
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun ImMessageRow(
    message: ImMessageDto,
    isMine: Boolean,
    showSenderName: Boolean,
    repository: ImRepository,
    downloadingAttachmentId: String?,
    onLongPress: (ImMessageDto) -> Unit,
    onOpenImage: (ImImagePayload) -> Unit,
    onDownloadFile: (ImFilePayload) -> Unit,
    onOpenLibraryCard: (ImLibraryCardPayload) -> Unit,
    onOpenNodeCard: (ImNodeCardPayload) -> Unit,
) {
    val colors = AppTheme.colors

    if (message.isRecalled) {
        val actor = message.recalledByName?.takeIf { it.isNotBlank() } ?: message.senderNameOrFallback
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .padding(vertical = 4.dp),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                text = "$actor 撤回了一条消息",
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textHint,
                modifier = Modifier
                    .clip(AppShapes.extraSmall)
                    .background(colors.fill)
                    .padding(horizontal = 12.dp, vertical = 4.dp),
            )
        }
        return
    }

    val bubbleBg = if (isMine) colors.purple else colors.card
    val bubbleTextColor = if (isMine) MaterialTheme.colorScheme.onPrimary else colors.textPrimary
    val bubbleSubColor = if (isMine) {
        MaterialTheme.colorScheme.onPrimary.copy(alpha = 0.80f)
    } else {
        colors.textSecondary
    }
    val timeText = ImTimeHelper.formatShortTime(message.createdAt)

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .padding(vertical = 3.dp),
        horizontalAlignment = if (isMine) Alignment.End else Alignment.Start,
    ) {
        if (showSenderName && !isMine) {
            Text(
                text = message.senderNameOrFallback,
                style = MaterialTheme.typography.labelSmall,
                color = colors.textSecondary,
                modifier = Modifier.padding(start = 6.dp, bottom = 2.dp),
            )
        }

        Column(
            modifier = Modifier
                .widthIn(max = 286.dp)
                .clip(AppShapes.medium)
                .background(bubbleBg)
                .border(
                    width = if (isMine) 0.dp else 1.dp,
                    color = if (isMine) colors.purple else colors.line,
                    shape = AppShapes.medium,
                )
                .combinedClickable(
                    onClick = {},
                    onLongClick = { onLongPress(message) },
                )
                .padding(horizontal = 12.dp, vertical = 9.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            // 引用回复条（含动态脱敏「该消息已撤回」）
            message.replyTo?.let { reply ->
                ImReplyQuoteStrip(
                    reply = reply,
                    isMine = isMine,
                )
            }

            when (message.msgType) {
                "image" -> {
                    val img = message.imagePayload()
                    if (img != null) {
                        ImImageBubbleContent(
                            payload = img,
                            repository = repository,
                            onClick = { onOpenImage(img) },
                            onLongClick = { onLongPress(message) },
                        )
                    } else {
                        Text("[图片不可用]", style = MaterialTheme.typography.bodyMedium, color = bubbleSubColor)
                    }
                    if (message.contentOrEmpty().isNotBlank()) {
                        Text(
                            text = message.contentOrEmpty(),
                            style = MaterialTheme.typography.bodyMedium,
                            color = bubbleTextColor,
                        )
                    }
                }

                "file" -> {
                    val file = message.filePayload()
                    if (file != null) {
                        ImFileBubbleContent(
                            payload = file,
                            isMine = isMine,
                            isDownloading = downloadingAttachmentId == file.attachmentId,
                            onDownload = { onDownloadFile(file) },
                            onLongClick = { onLongPress(message) },
                        )
                    } else {
                        Text("[文件不可用]", style = MaterialTheme.typography.bodyMedium, color = bubbleSubColor)
                    }
                    if (message.contentOrEmpty().isNotBlank()) {
                        Text(
                            text = message.contentOrEmpty(),
                            style = MaterialTheme.typography.bodyMedium,
                            color = bubbleTextColor,
                        )
                    }
                }

                "library_card" -> {
                    val card = message.libraryCardPayload()
                    if (card != null) {
                        ImLibraryCardBubbleContent(
                            card = card,
                            onClick = { onOpenLibraryCard(card) },
                            onLongClick = { onLongPress(message) },
                        )
                    } else {
                        Text("[知识库卡片]", style = MaterialTheme.typography.bodyMedium, color = bubbleSubColor)
                    }
                    if (message.contentOrEmpty().isNotBlank()) {
                        Text(
                            text = message.contentOrEmpty(),
                            style = MaterialTheme.typography.bodyMedium,
                            color = bubbleTextColor,
                        )
                    }
                }

                "node_card" -> {
                    val card = message.nodeCardPayload()
                    if (card != null) {
                        ImNodeCardBubbleContent(
                            card = card,
                            onClick = { onOpenNodeCard(card) },
                            onLongClick = { onLongPress(message) },
                        )
                    } else {
                        Text("[知识点卡片]", style = MaterialTheme.typography.bodyMedium, color = bubbleSubColor)
                    }
                    if (message.contentOrEmpty().isNotBlank()) {
                        Text(
                            text = message.contentOrEmpty(),
                            style = MaterialTheme.typography.bodyMedium,
                            color = bubbleTextColor,
                        )
                    }
                }

                else -> {
                    if (message.mentionAll) {
                        Text(
                            text = "@所有人",
                            style = MaterialTheme.typography.labelSmall,
                            color = if (isMine) MaterialTheme.colorScheme.onPrimary else colors.purpleDeep,
                        )
                    }
                    Text(
                        text = message.contentOrEmpty(),
                        style = MaterialTheme.typography.bodyLarge,
                        color = bubbleTextColor,
                    )
                }
            }
        }

        if (timeText.isNotBlank()) {
            Text(
                text = timeText,
                style = MaterialTheme.typography.labelSmall,
                color = colors.textHint,
                modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
            )
        }
    }
}

@Composable
private fun ImReplyQuoteStrip(
    reply: ImReplyPreviewDto,
    isMine: Boolean,
) {
    val colors = AppTheme.colors
    val stripBg = if (isMine) {
        MaterialTheme.colorScheme.onPrimary.copy(alpha = 0.16f)
    } else {
        colors.page
    }
    val barColor = if (isMine) MaterialTheme.colorScheme.onPrimary else colors.purple
    val titleColor = if (isMine) MaterialTheme.colorScheme.onPrimary else colors.purpleDeep
    val bodyColor = if (isMine) {
        MaterialTheme.colorScheme.onPrimary.copy(alpha = 0.85f)
    } else {
        colors.textSecondary
    }

    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.small)
            .background(stripBg)
            .padding(horizontal = 8.dp, vertical = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Box(
            modifier = Modifier
                .width(3.dp)
                .height(30.dp)
                .clip(CircleShape)
                .background(barColor),
        )
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = reply.senderNameOrFallback,
                style = MaterialTheme.typography.labelSmall,
                color = titleColor,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = reply.previewOrFallback,
                style = MaterialTheme.typography.bodyMedium,
                fontStyle = if (reply.isRecalled) FontStyle.Italic else FontStyle.Normal,
                color = bodyColor,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun ImImageBubbleContent(
    payload: ImImagePayload,
    repository: ImRepository,
    onClick: () -> Unit,
    onLongClick: () -> Unit,
) {
    val colors = AppTheme.colors
    var thumb by remember(payload.attachmentId) { mutableStateOf<Bitmap?>(null) }
    var failed by remember(payload.attachmentId) { mutableStateOf(false) }

    LaunchedEffect(payload.attachmentId) {
        failed = false
        when (val res = repository.getOrFetchImageBytes(payload.attachmentId)) {
            is ApiResult.Success -> {
                val decoded = withContext(Dispatchers.Default) {
                    ImImageDecoder.decodeSampledBitmap(res.value, maxEdgePx = 1024)
                }
                if (decoded != null) thumb = decoded else failed = true
            }

            is ApiResult.Failure -> failed = true
        }
    }

    Box(
        modifier = Modifier
            .widthIn(min = 140.dp, max = 230.dp)
            .height(170.dp)
            .clip(AppShapes.small)
            .background(colors.fill)
            .combinedClickable(
                role = Role.Image,
                onClick = onClick,
                onLongClick = onLongClick,
            ),
        contentAlignment = Alignment.Center,
    ) {
        when {
            thumb != null -> Image(
                bitmap = thumb!!.asImageBitmap(),
                contentDescription = payload.filename,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxWidth().height(170.dp),
            )

            failed -> Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Icon(
                    imageVector = Icons.Outlined.BrokenImage,
                    contentDescription = null,
                    tint = colors.textHint,
                    modifier = Modifier.size(24.dp),
                )
                Text("图片加载失败", style = MaterialTheme.typography.labelSmall, color = colors.textHint)
            }

            else -> AppCircularProgress(diameter = 22.dp, color = colors.purple, strokeWidth = 2.dp)
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun ImFileBubbleContent(
    payload: ImFilePayload,
    isMine: Boolean,
    isDownloading: Boolean,
    onDownload: () -> Unit,
    onLongClick: () -> Unit,
) {
    val colors = AppTheme.colors
    val cardBg = if (isMine) colors.card else colors.page
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.small)
            .background(cardBg)
            .border(1.dp, colors.line, AppShapes.small)
            .combinedClickable(
                enabled = !isDownloading,
                role = Role.Button,
                onClick = onDownload,
                onLongClick = onLongClick,
            )
            .padding(10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Box(
            modifier = Modifier
                .size(36.dp)
                .clip(AppShapes.small)
                .background(colors.soft),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                imageVector = Icons.AutoMirrored.Outlined.InsertDriveFile,
                contentDescription = null,
                tint = colors.purple,
                modifier = Modifier.size(20.dp),
            )
        }
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = payload.filename,
                style = MaterialTheme.typography.labelMedium,
                color = colors.textPrimary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                text = ImTimeHelper.formatFileSize(payload.sizeBytes),
                style = MaterialTheme.typography.labelSmall,
                color = colors.textSecondary,
            )
        }
        if (isDownloading) {
            AppCircularProgress(diameter = 18.dp, color = colors.purple, strokeWidth = 2.dp)
        } else {
            Icon(
                imageVector = Icons.Outlined.Download,
                contentDescription = "下载文件",
                tint = colors.purple,
                modifier = Modifier.size(20.dp),
            )
        }
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun ImLibraryCardBubbleContent(
    card: ImLibraryCardPayload,
    onClick: () -> Unit,
    onLongClick: () -> Unit,
) {
    val colors = AppTheme.colors
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.small)
            .background(colors.card)
            .border(1.dp, colors.softBorder, AppShapes.small)
            .combinedClickable(
                role = Role.Button,
                onClick = onClick,
                onLongClick = onLongClick,
            )
            .padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Icon(
                imageVector = Icons.Outlined.AutoStories,
                contentDescription = null,
                tint = colors.purple,
                modifier = Modifier.size(16.dp),
            )
            Text(
                text = "知识库分享",
                style = MaterialTheme.typography.labelSmall,
                color = colors.purpleDeep,
                modifier = Modifier.weight(1f),
            )
            Box(
                modifier = Modifier
                    .clip(AppShapes.extraSmall)
                    .background(if (card.isPublic) colors.soft else colors.fill)
                    .padding(horizontal = 6.dp, vertical = 2.dp),
            ) {
                Text(
                    text = if (card.isPublic) "公开" else "协作/私密",
                    style = MaterialTheme.typography.labelSmall,
                    color = if (card.isPublic) colors.purpleDeep else colors.textSecondary,
                )
            }
        }
        Text(
            text = card.name,
            style = MaterialTheme.typography.titleSmall,
            color = colors.textPrimary,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        val cardSubjects = card.resolvedSubjects()
        if (cardSubjects.isNotEmpty()) {
            SubjectChipsRow(
                subjects = cardSubjects,
                maxVisible = 3,
                compact = true,
            )
        }
        if (card.description.isNotBlank()) {
            Text(
                text = card.description,
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textSecondary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
        Text(
            text = "${card.nodeCount} 节点 · ${card.docCount} 资料 · ${card.questionCount} 题",
            style = MaterialTheme.typography.labelSmall,
            color = colors.textHint,
        )
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun ImNodeCardBubbleContent(
    card: ImNodeCardPayload,
    onClick: () -> Unit,
    onLongClick: () -> Unit,
) {
    val colors = AppTheme.colors
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.small)
            .background(colors.card)
            .border(1.dp, colors.softBorder, AppShapes.small)
            .combinedClickable(
                role = Role.Button,
                onClick = onClick,
                onLongClick = onLongClick,
            )
            .padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Icon(
                imageVector = Icons.Outlined.AccountTree,
                contentDescription = null,
                tint = colors.purple,
                modifier = Modifier.size(16.dp),
            )
            Text(
                text = card.libraryName.ifBlank { "知识点分享" },
                style = MaterialTheme.typography.labelSmall,
                color = colors.purpleDeep,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
        }
        Text(
            text = card.nodeName,
            style = MaterialTheme.typography.titleSmall,
            color = colors.textPrimary,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        if (card.summary.isNotBlank()) {
            Text(
                text = card.summary,
                style = MaterialTheme.typography.bodyMedium,
                color = colors.textSecondary,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
        val meta = buildList {
            if (card.subject.isNotBlank()) add(card.subject)
            if (card.sectionCount > 0) add("${card.sectionCount} 小节")
        }.joinToString(" · ")
        if (meta.isNotBlank()) {
            Text(text = meta, style = MaterialTheme.typography.labelSmall, color = colors.textHint)
        }
    }
}

/**
 * 长按消息弹出的操作菜单（引用回复 / 复制文本 / 撤回）。
 */
@Composable
fun ImMessageActionDialog(
    message: ImMessageDto,
    canReply: Boolean,
    canRecall: Boolean,
    onReply: () -> Unit,
    onCopyText: (() -> Unit)?,
    onRecall: () -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = AppTheme.colors
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = colors.card,
        title = { Text("消息操作", style = MaterialTheme.typography.titleMedium) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (canReply) {
                    MessageActionRow(
                        icon = Icons.AutoMirrored.Outlined.Reply,
                        label = "引用回复",
                        tint = colors.textPrimary,
                        onClick = {
                            onDismiss()
                            onReply()
                        },
                    )
                }
                if (onCopyText != null) {
                    MessageActionRow(
                        icon = Icons.Outlined.ContentCopy,
                        label = "复制正文",
                        tint = colors.textPrimary,
                        onClick = {
                            onDismiss()
                            onCopyText()
                        },
                    )
                }
                if (canRecall) {
                    MessageActionRow(
                        icon = Icons.AutoMirrored.Outlined.Undo,
                        label = "撤回消息",
                        tint = MaterialTheme.colorScheme.error,
                        onClick = {
                            onDismiss()
                            onRecall()
                        },
                    )
                }
            }
        },
        confirmButton = {
            TextButton(onClick = onDismiss) {
                Text("取消", color = colors.textSecondary)
            }
        },
    )
}

@Composable
private fun MessageActionRow(
    icon: androidx.compose.ui.graphics.vector.ImageVector,
    label: String,
    tint: androidx.compose.ui.graphics.Color,
    onClick: () -> Unit,
) {
    val colors = AppTheme.colors
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(AppShapes.small)
            .background(colors.page)
            .clickable(role = Role.Button, onClick = onClick)
            .padding(horizontal = 14.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Icon(imageVector = icon, contentDescription = null, tint = tint, modifier = Modifier.size(18.dp))
        Text(text = label, style = MaterialTheme.typography.bodyLarge, color = tint)
    }
}
