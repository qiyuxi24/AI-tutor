package com.example.myapplication.ui.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class TabDestinationTest {

    @Test
    fun `底栏包含 6 个 Tab 且顺序与文案符合窄屏规范`() {
        val entries = TabDestination.entries
        assertEquals(6, entries.size)
        assertEquals(
            listOf("chat", "discover", "progress", "graph", "quiz", "me"),
            entries.map { it.route },
        )
        assertEquals(
            listOf("AI-tutor", "发现", "进度", "图谱", "出题", "我的"),
            entries.map { it.label },
        )
    }

    @Test
    fun `所有 Tab route 唯一且默认落在对话页`() {
        val routes = TabDestination.entries.map { it.route }
        assertEquals(routes.size, routes.toSet().size)
        assertEquals(TabDestination.Chat, TabDestination.Default)
    }

    @Test
    fun `fromRoute 正确恢复 discover 与未知 route 返回 null`() {
        assertEquals(TabDestination.Discover, TabDestination.fromRoute("discover"))
        assertEquals(TabDestination.Graph, TabDestination.fromRoute("graph"))
        assertNull(TabDestination.fromRoute("unknown"))
        assertNull(TabDestination.fromRoute(null))
    }
}
