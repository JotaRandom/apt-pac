# apt-pac fish completion

function __fish_apt_pac_needs_command
    set cmd (commandline -opc)
    if [ (count $cmd) -eq 1 ]
        return 0
    end
    return 1
end

function __fish_apt_pac_using_command
    set cmd (commandline -opc)
    if [ (count $cmd) -gt 1 ]
        if [ $argv[1] = $cmd[2] ]
            return 0
        end
    end
    return 1
end

# Commands
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a update -d 'Update package database'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a upgrade -d 'Upgrade all installed packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a dist-upgrade -d 'Upgrade all installed packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a full-upgrade -d 'Upgrade all installed packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a install -d 'Install packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a reinstall -d 'Reinstall packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a remove -d 'Remove packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a purge -d 'Remove packages and configuration'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a autoremove -d 'Remove orphaned packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a search -d 'Search for packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a show -d 'Show package details'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a list -d 'List packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a depends -d 'Show package dependencies'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a rdepends -d 'Show reverse dependencies'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a policy -d 'Show package policy'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a madison -d 'Show available versions'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a source -d 'Download package source'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a build-dep -d 'Install build dependencies'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a showsrc -d 'Show source package info'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a check -d 'Verify database integrity'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a clean -d 'Remove cached packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a autoclean -d 'Remove old cached packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a stats -d 'Show package statistics'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a edit-sources -d 'Edit pacman.conf'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a history -d 'Show pacman package history and analytics'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a log -d 'Alias for history'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a aur -d 'AUR actions (vote, unvote, flag, unflag) and --aur mirrors'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a repo -d 'Create and manage local custom pacman repositories'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a rollback -d 'Manage system snapshots and rollbacks (snapper/timeshift)'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a config -d 'Display pacman configuration'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a config-diff -d 'Review and diff .pacnew/.pacsave config files'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a pacdiff -d 'Alias for config-diff'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a file-search -d 'Search for file in packages'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a changelog -d 'View package changelog'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a scripts -d 'View package scripts'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a apt-mark -d 'Mark packages as auto/manual or show IgnorePkg holds'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a mark -d 'Alias for apt-mark'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a pkgnames -d 'List package names'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a dotty -d 'Generate dependency graph'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a apt-key -d 'Manage GPG keys'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a key -d 'Manage GPG keys (alias)'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a add-repository -d 'Add repository info'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a download -d 'Download packages without installing'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a help -d 'Show package manpage'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a news -d 'Show Arch Linux news'

complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a moo -d 'Have you mooed today?'
complete -f -c apt-pac -n '__fish_apt_pac_needs_command' -a pacman -d 'Waka waka!'

# Options
complete -f -c apt-pac -s y -l yes -d 'Automatic yes to prompts'
complete -f -c apt-pac -s q -l quiet -d 'Quiet output'
complete -f -c apt-pac -l verbose -d 'Verbose output'
complete -f -c apt-pac -s s -l simulate -d 'Simulation mode'
complete -f -c apt-pac -l dry-run -d 'Simulation mode'
complete -f -c apt-pac -l download-only -d 'Download only'
complete -f -c apt-pac -s f -l fix-broken -d 'Fix broken dependencies'
complete -f -c apt-pac -l no-install-recommends -d 'Skip optional dependencies'
complete -f -c apt-pac -l only-upgrade -d 'Only upgrade installed packages'
complete -f -c apt-pac -l official -d 'Only official repositories'
complete -f -c apt-pac -l aur -d 'Only AUR'
complete -f -c apt-pac -l aur-only -d 'Only AUR'
complete -f -c apt-pac -l devel -d 'Check AUR VCS packages for upstream updates'
complete -f -c apt-pac -l no-devel -d 'Skip upstream checks for AUR VCS packages'
complete -f -c apt-pac -s t -l target-release -d 'APT pinning note (uses repo order in pacman.conf)'
complete -f -c apt-pac -l default-release -d 'APT pinning note (uses repo order in pacman.conf)'
complete -f -c apt-pac -l no-log -d 'Do not write command history log'
complete -f -c apt-pac -s v -l version -d 'Show version'
complete -f -c apt-pac -s h -l help -d 'Show help'

# Arguments
complete -f -c apt-pac -n '__fish_apt_pac_using_command install' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command reinstall' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command remove' -a '(__fish_print_installed_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command purge' -a '(__fish_print_installed_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command show' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command depends' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command rdepends' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command source' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command build-dep' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command showsrc' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command madison' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command policy' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command changelog' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command scripts' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command dotty' -a '(__fish_print_packages)'
complete -f -c apt-pac -n '__fish_apt_pac_using_command download' -a '(__fish_print_packages)'

complete -f -c apt-pac -n '__fish_apt_pac_using_command apt-mark' -a 'auto manual showhold hold unhold'
complete -f -c apt-pac -n '__fish_apt_pac_using_command mark' -a 'auto manual showhold hold unhold'
complete -f -c apt-pac -n '__fish_apt_pac_using_command apt-key' -a 'add list del delete remove adv'
complete -f -c apt-pac -n '__fish_apt_pac_using_command key' -a 'add list del delete remove adv'
complete -f -c apt-pac -n '__fish_apt_pac_using_command list' -a '--installed --upgradable --manual-installed --all-versions --repo'
complete -f -c apt-pac -n '__fish_apt_pac_using_command history' -a '-n --limit --stats --analytics --commands'
complete -f -c apt-pac -n '__fish_apt_pac_using_command log' -a '-n --limit --stats --analytics --commands'
complete -f -c apt-pac -n '__fish_apt_pac_using_command aur' -a 'vote unvote flag unflag search show update upgrade'
complete -f -c apt-pac -n '__fish_apt_pac_using_command repo' -a 'init add remove list'
complete -f -c apt-pac -n '__fish_apt_pac_using_command rollback' -a 'status list create restore'
complete -f -c apt-pac -n '__fish_apt_pac_using_command search' -l aur -d 'Search only AUR'
complete -f -c apt-pac -n '__fish_apt_pac_using_command search' -l official -d 'Search only official repos'
