/**
 * librarySubjects.js + plazaCache.js 纯函数单测（TDD）
 */
import { describe, it, expect, beforeEach } from 'vitest'
import {
  MAX_LIBRARY_SUBJECTS,
  MAX_SUBJECT_LEN,
  normalizeSubjectsInput,
  resolveLibrarySubjects,
  splitDisplaySubjects,
} from './librarySubjects.js'
import {
  clearPlazaCache,
  getPlazaCacheUserKey,
  makePlazaQueryKey,
  readPlazaCache,
  writePlazaListCache,
  writePlazaSubjectsCache,
} from './plazaCache.js'

describe('librarySubjects 纯辅助函数', () => {
  it('暴露固定上限常量 MAX_LIBRARY_SUBJECTS=5 与 MAX_SUBJECT_LEN=24', () => {
    expect(MAX_LIBRARY_SUBJECTS).toBe(5)
    expect(MAX_SUBJECT_LEN).toBe(24)
  })

  it('normalizeSubjectsInput 去空白、去空项、按 24 字符截断、保序去重且最多保留 5 个', () => {
    const longTag = '一二三四五六七八九十甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳'
    const result = normalizeSubjectsInput([
      '  数据结构  ',
      '',
      '   ',
      '数据结构',
      longTag,
      '操作系统',
      '计算机网络',
      '编译原理',
      '离散数学',
    ])

    expect(result).toHaveLength(5)
    expect(result[0]).toBe('数据结构')
    expect(Array.from(result[1])).toHaveLength(24)
    expect(result[2]).toBe('操作系统')
    expect(result[3]).toBe('计算机网络')
    expect(result[4]).toBe('编译原理')
  })

  it('normalizeSubjectsInput 支持按中英文逗号拆分字符串输入', () => {
    expect(normalizeSubjectsInput('高等数学, 线性代数，概率论, 高等数学')).toEqual([
      '高等数学',
      '线性代数',
      '概率论',
    ])
  })

  it('resolveLibrarySubjects 优先使用 subjects 数组，旧数据回退单字段 subject', () => {
    expect(
      resolveLibrarySubjects({
        subjects: ['数据结构', '算法'],
        subject: '数据结构',
      }),
    ).toEqual(['数据结构', '算法'])

    expect(
      resolveLibrarySubjects({
        subjects: [],
        subject: '操作系统',
      }),
    ).toEqual(['操作系统'])

    expect(resolveLibrarySubjects({ subject: '  物理  ' })).toEqual(['物理'])
    expect(resolveLibrarySubjects(null)).toEqual([])
    expect(resolveLibrarySubjects({})).toEqual([])
  })

  it('splitDisplaySubjects 按上限截断并生成 +N 溢出数量与 tooltip 文本', () => {
    const split = splitDisplaySubjects(
      { subjects: ['数据结构', '算法', '操作系统', '计算机网络', '编译原理'] },
      3,
    )
    expect(split.all).toEqual(['数据结构', '算法', '操作系统', '计算机网络', '编译原理'])
    expect(split.visible).toEqual(['数据结构', '算法', '操作系统'])
    expect(split.overflowCount).toBe(2)
    expect(split.overflowTitle).toBe('计算机网络、编译原理')
    expect(split.allTitle).toBe('数据结构、算法、操作系统、计算机网络、编译原理')

    const exact = splitDisplaySubjects({ subjects: ['数学', '物理'] }, 3)
    expect(exact.visible).toEqual(['数学', '物理'])
    expect(exact.overflowCount).toBe(0)
    expect(exact.overflowTitle).toBe('')
  })
})

describe('plazaCache 模块级 SWR 缓存', () => {
  beforeEach(() => {
    clearPlazaCache()
  })

  it('按用户隔离缓存并在切换用户或 clearPlazaCache 后失效', () => {
    const qk = makePlazaQueryKey({ q: '', subject: '', sort: 'popular', page: 1, page_size: 12 })
    const userA = getPlazaCacheUserKey({ id: 1, username: 'alice' })
    const userB = getPlazaCacheUserKey({ id: 2, username: 'bob' })

    writePlazaSubjectsCache(userA, [{ subject: '数据结构', count: 3 }])
    writePlazaListCache(userA, qk, {
      items: [{ id: 'lib_1', name: '数据结构' }],
      pagination: { page: 1, page_size: 12, total_items: 1, total_pages: 1 },
    })

    const hitA = readPlazaCache(userA, qk)
    expect(hitA.subjects).toHaveLength(1)
    expect(hitA.list?.items[0].id).toBe('lib_1')

    // 切换用户读取返回未命中并清空旧用户数据
    const hitB = readPlazaCache(userB, qk)
    expect(hitB.subjects).toBeNull()
    expect(hitB.list).toBeNull()

    // 再回用户 A 也已被隔离清空
    expect(readPlazaCache(userA, qk).list).toBeNull()
  })

  it('getPlazaCacheUserKey 兼容 authUser.user_id 形态', () => {
    expect(getPlazaCacheUserKey({ user_id: 42, username: 'carol' })).toBe('42:carol')
  })
})
