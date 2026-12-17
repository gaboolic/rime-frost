-- 单词翻译（释义显示在候选词后面，而不是当成候选词）
--
-- 数据源就是方案里原本给 simplifier@chinese_english 用的两张 opencc 词表：
--   opencc/chinese_english.txt   中文 → 英文（约 5.4 万条）
--   opencc/english_chinese.txt   英文 → 中文（约 4.4 万条）
-- 词表每行是「词条<TAB>词条 释义」。原设计里 simplifier 会按不换行空格（U+00A0）
-- 把释义拆成多条候选，本滤镜把整行释义整理成一句挂到 cand.comment 上。
--
-- 开关沿用方案里的 chinese_english（翻译关 / 翻译开）。
-- 用法：engine/filters 里用 lua_filter@*en_gloss 替换 simplifier@chinese_english
--
-- en_gloss:
--   max_len: 32    # 释义最长显示字符数，超出截断加 …（0 表示不截断）
--   translate_english: true   # 打英文时也显示中文释义；只要「中文 → 英文释义」就设 false
--   prefix: " 〔"  # 释义前面的分隔（默认「空格 + 全角左括号」，把释义和候选词拉开）
--   suffix: "〕"   # 释义的收尾
--   first_only: false  # 只给第一个候选加释义，其余候选保持干净

local M = {}

local dicts = nil -- 整个进程只解析一次

local NBSP = '\194\160' -- U+00A0，opencc 词表里用来分隔多个释义

-- 把一行词表中的「词条<TAB>词条 释义」整理成一句可读的释义
local function make_gloss(key, raw)
    -- 词表里的不换行空格既有当分隔符用的，也有误混进短语中间的，
    -- 一律当普通空格处理，保证「一劳永逸 → get it done once and for all」这类短语完整
    raw = raw:gsub(NBSP, ' ')
    -- 去掉开头的词条自身
    if raw:sub(1, #key) == key then
        local rest = raw:sub(#key + 1)
        if rest:sub(1, 1) == ' ' then
            raw = rest
        end
    end
    raw = raw:gsub('%s+', ' '):gsub('^ +', ''):gsub(' +$', '')
    if raw == '' then
        return nil
    end
    return raw
end

local function load_dict(path, out)
    local file = io.open(path, 'r')
    if not file then
        return 0
    end
    local count = 0
    for line in file:lines() do
        -- 表头注释行以 - 开头
        if line ~= '' and line:sub(1, 1) ~= '-' then
            local key, value = line:match('^([^\t]+)\t(.+)$')
            if key then
                local gloss = make_gloss(key, value)
                if gloss then
                    out[key] = gloss
                    count = count + 1
                end
            end
        end
    end
    file:close()
    return count
end

local function load_all()
    if dicts then
        return dicts
    end
    local dir = rime_api.get_user_data_dir()
    local zh2en, en2zh = {}, {}
    local n1 = load_dict(dir .. '/opencc/chinese_english.txt', zh2en)
    local n2 = load_dict(dir .. '/opencc/english_chinese.txt', en2zh)
    if n1 == 0 and rime_api.get_shared_data_dir then
        n1 = load_dict(rime_api.get_shared_data_dir() .. '/opencc/chinese_english.txt', zh2en)
        n2 = load_dict(rime_api.get_shared_data_dir() .. '/opencc/english_chinese.txt', en2zh)
    end
    -- 英文词条大小写不敏感：Hello / hello / HELLO 都能查
    local en2zh_lower = {}
    for key, value in pairs(en2zh) do
        en2zh_lower[key:lower()] = value
    end
    dicts = { zh2en = zh2en, en2zh = en2zh, en2zh_lower = en2zh_lower, count = n1 + n2 }
    return dicts
end

local function truncate(text, max_len)
    if max_len <= 0 or utf8.len(text) == nil or utf8.len(text) <= max_len then
        return text
    end
    local cut = utf8.offset(text, max_len + 1)
    if not cut then
        return text
    end
    return text:sub(1, cut - 1) .. '…'
end

function M.init(env)
    local config = env.engine.schema.config
    env.name_space = env.name_space:gsub('^*', '')
    M.max_len = config:get_int(env.name_space .. '/max_len') or 32
    local flag = config:get_bool(env.name_space .. '/translate_english')
    M.translate_english = (flag == nil) and true or flag
    M.prefix = config:get_string(env.name_space .. '/prefix') or ' 〔'
    M.suffix = config:get_string(env.name_space .. '/suffix') or '〕'
    M.first_only = config:get_bool(env.name_space .. '/first_only') or false
    M.d = load_all()
    -- 词表缺失时不要每条候选都去查空表
    M.enabled = M.d.count > 0
end

function M.func(input, env)
    if not M.enabled or not env.engine.context:get_option('chinese_english') then
        for cand in input:iter() do
            yield(cand)
        end
        return
    end
    local zh2en, en2zh, en2zh_lower = M.d.zh2en, M.d.en2zh, M.d.en2zh_lower
    local index = 0
    for cand in input:iter() do
        index = index + 1
        local text = cand.text
        local gloss
        if not (M.first_only and index > 1) then
            gloss = zh2en[text]
            if not gloss and M.translate_english then
                gloss = en2zh[text]
                if not gloss and text:match('^%a') then
                    gloss = en2zh_lower[text:lower()]
                end
            end
        end
        if gloss then
            -- 用前后缀把释义和候选词隔开，避免糊成一串
            local decorated = M.prefix .. truncate(gloss, M.max_len) .. M.suffix
            local comment = cand.comment or ''
            if comment == '' then
                cand.comment = decorated
            else
                cand.comment = comment .. decorated
            end
        end
        yield(cand)
    end
end

return M
