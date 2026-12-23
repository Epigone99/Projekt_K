-- ==========================================
-- 1. OPTIONS DE BASE (Norme Epitech)
-- ==========================================
vim.opt.number = true
vim.opt.mouse = 'a'
vim.opt.expandtab = true
vim.opt.shiftwidth = 4
vim.opt.tabstop = 4
vim.opt.termguicolors = true
vim.opt.clipboard = "unnamedplus"

--- ==========================================
-- 2. TRANSPARENCE (Fond transparent permanent)
-- ==========================================
local function set_transparency()
    local groups = { "Normal", "NormalFloat", "NormalNC", "LineNr", "SignColumn", "EndOfBuffer", "MsgArea" }
    for _, group in ipairs(groups) do
        vim.api.nvim_set_hl(0, group, { bg = "none", ctermbg = "none" })
    end
end

set_transparency()

vim.api.nvim_create_autocmd({ "ColorScheme", "VimEnter", "BufEnter" }, {
    callback = set_transparency,
})
-- ==========================================
-- 3. HEADER EPITECH (Espace + h)
-- ==========================================
vim.g.mapleader = " "

local function insert_epitech_header()
    local filename = vim.fn.expand('%:t')
    local year = os.date('%Y')
    local user = vim.fn.getenv('USER') or 'login'
    local header = {
        "/*",
        "** EPITECH PROJECT, " .. year,
        "** " .. filename,
        "** File description:",
        "** description",
        "*/",
        ""
    }
    vim.api.nvim_buf_set_lines(0, 0, 0, false, header)
end

vim.keymap.set('n', '<leader>h', insert_epitech_header, { noremap = true, silent = true })

-- ==========================================
-- 4. PANNEAU LATÉRAL UNIQUE (Agy & Terminal)
-- ==========================================
local function toggle_side_panel(target_type)
    local active_win = nil
    local active_type = nil

    -- Recherche d'un terminal déjà ouvert dans les fenêtres actives
    for _, win in ipairs(vim.api.nvim_list_wins()) do
        local buf = vim.api.nvim_win_get_buf(win)
        if vim.bo[buf].buftype == "terminal" then
            local bufname = vim.api.nvim_buf_get_name(buf)
            if string.match(bufname, "agy") then
                active_win = win
                active_type = "agy"
            else
                active_win = win
                active_type = "term"
            end
            break
        end
    end

    -- Si un panneau terminal est déjà présent, on le ferme
    if active_win then
        vim.api.nvim_win_close(active_win, true)
        -- Si l'utilisateur a appuyé sur le même raccourci, on s'arrête là (simple fermeture)
        if active_type == target_type then
            return
        end
    end

    -- Calcul de la largeur (25% de l'écran ou 30 colonnes minimum)
    local width = math.floor(vim.o.columns * 0.25)
    if width < 30 then width = 30 end

    -- Ouverture au même emplacement (panneau latéral droit)
    -- (Remplacer 'botright' par 'topleft' si vous souhaitez ouvrir à gauche)
    local command = (target_type == "agy") and "terminal agy" or "terminal"
    vim.cmd('botright ' .. width .. 'vsplit | ' .. command)
    vim.cmd('startinsert')
end

-- Raccourcis Normal mode
vim.keymap.set('n', '<leader>a', function() toggle_side_panel("agy") end, { noremap = true, silent = true, desc = "Toggle Agy" })
vim.keymap.set('n', '<leader>t', function() toggle_side_panel("term") end, { noremap = true, silent = true, desc = "Toggle Terminal" })

-- Quitter le mode insertion du terminal avec Échap
vim.keymap.set('t', '<Esc>', '<C-\\><C-n>', { noremap = true })

-- ==========================================
-- 5. GESTIONNAIRE LAZY & TREESITTER
-- ==========================================
local lazypath = vim.fn.stdpath("data") .. "/lazy/lazy.nvim"
local uv = vim.uv or vim.loop
if not uv.fs_stat(lazypath) then
  vim.fn.system({
    "git", "clone", "--filter=blob:none",
    "https://github.com/folke/lazy.nvim.git",
    "--branch=stable",
    lazypath,
  })
end
vim.opt.rtp:prepend(lazypath)

require("lazy").setup({
  -- 1. Thème Tokyonight transparent
  {
    "folke/tokyonight.nvim",
    lazy = false,
    priority = 1000,
    opts = {
      transparent = true,
      styles = { sidebars = "transparent", floats = "transparent" },
    },
    config = function(_, opts)
      require("tokyonight").setup(opts)
      vim.cmd("colorscheme tokyonight")
    end,
  },

  -- 2. Coloration Tree-sitter
  {
    "nvim-treesitter/nvim-treesitter",
    branch = "master",
    lazy = false,
    priority = 900,
    build = ":TSUpdate",
    config = function()
      require("nvim-treesitter.configs").setup({
        ensure_installed = { "c", "lua", "vim", "vimdoc" },
        auto_install = true,
        highlight = { enable = true, additional_vim_regex_highlighting = false },
      })
    end,
  },

  -- 3. Fermeture automatique des parenthèses/crochets
  {
    "windwp/nvim-autopairs",
    event = "InsertEnter",
    config = function()
      require("nvim-autopairs").setup({ check_ts = true })
    end,
  },

  -- 4. Connexion au serveur C (compatible Neovim 0.11 sans avertissement)
  {
    "neovim/nvim-lspconfig",
    config = function()
      local capabilities = require("cmp_nvim_lsp").default_capabilities()
      local clangd_opts = {
        cmd = { "clangd", "--background-index" },
        capabilities = capabilities,
      }

      if vim.lsp.config then
        vim.lsp.config("clangd", clangd_opts)
        vim.lsp.enable("clangd")
      else
        require("lspconfig").clangd.setup(clangd_opts)
      end
    end,
  },

  -- 5. Autocomplétion discrète (1 seule suggestion + Ghost text)
  {
    "hrsh7th/nvim-cmp",
    event = "InsertEnter",
    dependencies = {
      "hrsh7th/cmp-nvim-lsp",
      "hrsh7th/cmp-buffer",
    },
    config = function()
      local cmp = require("cmp")
      cmp.setup({
        performance = {
          max_view_entries = 1,
        },
        window = {
          completion = cmp.config.window.bordered(),
          documentation = cmp.config.disable,
        },
        formatting = {
          fields = { "abbr" },
        },
        experimental = {
          ghost_text = true,
        },
        mapping = cmp.mapping.preset.insert({
          ["<Tab>"] = cmp.mapping.select_next_item(),
          ["<CR>"] = cmp.mapping.confirm({ select = true }),
        }),
        sources = cmp.config.sources({
          { name = "nvim_lsp", max_item_count = 1 },
          { name = "buffer", max_item_count = 1 },
        }),
      })
    end,
  },

    {
        'nvim-telescope/telescope.nvim',
        tag = '0.1.8',
        -- plenary est une librairie Lua indispensable pour Telescope
        dependencies = { 'nvim-lua/plenary.nvim' },
    
        config = function()
            local telescope = require('telescope')
            local builtin = require('telescope.builtin')
        
            -- Configuration de base pour un fond transparent et un rendu propre
            telescope.setup({
                defaults = {
                    file_ignore_patterns = { "node_modules", ".git/" },
                    -- Optionnel : utilise fdfind qui est le nom du paquet sur Ubuntu
                    find_command = { "fdfind", "--type", "f", "--strip-cwd-prefix" }
                }
            })
        
            -- Les raccourcis clavier
            vim.keymap.set('n', '<C-p>', builtin.find_files, { desc = 'Telescope : Fichiers' })
            vim.keymap.set('n', '<leader>fg', builtin.live_grep, { desc = 'Telescope : Texte (Grep)' })
        end
    }
})
