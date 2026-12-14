package com.example.myapplication.ui.shell

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.myapplication.ui.theme.AppDimens
import com.example.myapplication.ui.theme.AppShapes
import com.example.myapplication.ui.theme.AppTheme

/**
 * 格式化底栏角标文案：`<= 0` 返回 `null`（不显示），`1..99` 原样显示，`>= 100` 显示 `99+`。
 */
fun formatBottomBarBadge(count: Int): String? = when {
    count <= 0 -> null
    count > 99 -> "99+"
    else -> count.toString()
}

/**
 * 底部导航栏（自绘，不用 M3 的 `NavigationBar`）。
 *
 * 紧凑 7 Tab 布局：保留 `MaterialTheme.typography.labelSmall`（9.5sp），图标 `20.dp`，
 * 水平内边距 `1.dp`，`maxLines = 1` + `softWrap = false`，确保 360dp~411dp 单行零截断，
 * 并在 [TabDestination.Messages] 图标右上角叠加未读角标。
 *
 * @param current 当前选中 tab
 * @param onSelect 点击回调。**只上报事件，不自己改状态**（状态归 Screen 层持有）。
 * @param imBadgeCount 消息未读 + 待处理好友申请聚合角标数。
 */
@Composable
fun AppBottomBar(
    current: TabDestination,
    onSelect: (TabDestination) -> Unit,
    imBadgeCount: Int = 0,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors

    Row(
        modifier = modifier
            .fillMaxWidth()
            .background(colors.card)
            .navigationBarsPadding()
            .height(AppDimens.TabBarHeight)
            .selectableGroup(),
        horizontalArrangement = Arrangement.SpaceEvenly,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        TabDestination.entries.forEach { tab ->
            val badge = if (tab == TabDestination.Messages) {
                formatBottomBarBadge(imBadgeCount)
            } else {
                null
            }
            BottomBarItem(
                tab = tab,
                selected = tab == current,
                badgeText = badge,
                onClick = { onSelect(tab) },
                modifier = Modifier.weight(1f),
            )
        }
    }
}

@Composable
private fun BottomBarItem(
    tab: TabDestination,
    selected: Boolean,
    badgeText: String?,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = AppTheme.colors
    val tint = if (selected) colors.purple else colors.textHint

    Column(
        modifier = modifier
            .clip(AppShapes.small)
            .selectable(
                selected = selected,
                onClick = onClick,
                role = Role.Tab,
            )
            .padding(horizontal = 1.dp, vertical = 6.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Box(contentAlignment = Alignment.TopEnd) {
            Icon(
                imageVector = tab.icon,
                contentDescription = null,
                tint = tint,
                modifier = Modifier.size(20.dp),
            )
            if (badgeText != null) {
                Box(
                    modifier = Modifier
                        .offset(x = 8.dp, y = (-5).dp)
                        .defaultMinSize(minWidth = 15.dp, minHeight = 15.dp)
                        .clip(CircleShape)
                        .background(MaterialTheme.colorScheme.error)
                        .padding(horizontal = 3.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        text = badgeText,
                        style = MaterialTheme.typography.labelSmall.copy(
                            fontSize = 8.5.sp,
                            lineHeight = 10.sp,
                        ),
                        color = MaterialTheme.colorScheme.onError,
                        maxLines = 1,
                        softWrap = false,
                    )
                }
            }
        }
        Text(
            text = tab.label,
            style = MaterialTheme.typography.labelSmall,
            color = tint,
            maxLines = 1,
            softWrap = false,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(top = 2.dp),
        )
    }
}
