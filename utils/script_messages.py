"""Translations of the lines that the helper scripts print into the update log.

The scripts write English, as they also run over SSH and in the journal. For the
browser, line_emitter() in utils/apt_run.py passes each line through here. The
English text has to match the script; a line without an entry stays as it is.
"""
import re

_LANGUAGES = ('de', 'es', 'fr', 'it')

# English text -> the same in the order of _LANGUAGES. {name} stands for a value
# the script fills in: a word, or the rest of the line for those in _REST.
_MESSAGES = {
    # ── tools/verify_release.py ──
    '{release}: signature verified': (
        '{release}: Signatur geprüft', '{release}: firma verificada',
        '{release} : signature vérifiée', '{release}: firma verificata'),
    'Helper scripts not updated: {reason}': (
        'Hilfsskripte nicht aktualisiert: {reason}', 'Scripts auxiliares no actualizados: {reason}',
        'Scripts auxiliaires non mis à jour : {reason}', 'Script ausiliari non aggiornati: {reason}'),

    # ── tools/install_permissions.sh ──
    'Helper scripts up to date ({path})': (
        'Hilfsskripte sind aktuell ({path})', 'Los scripts auxiliares están al día ({path})',
        'Scripts auxiliaires à jour ({path})', 'Script ausiliari aggiornati ({path})'),
    'Installing gpgv to check release signatures...': (
        'gpgv wird installiert, um Release-Signaturen zu prüfen...',
        'Instalando gpgv para comprobar las firmas de las versiones...',
        'Installation de gpgv pour vérifier les signatures des versions...',
        'Installazione di gpgv per verificare le firme delle versioni...'),
    'Could not install gpgv. Without it, updates cannot renew the helper scripts': (
        'gpgv konnte nicht installiert werden. Ohne gpgv können Updates die Hilfsskripte nicht erneuern',
        'No se pudo instalar gpgv. Sin él, las actualizaciones no pueden renovar los scripts auxiliares',
        "Impossible d'installer gpgv. Sans lui, les mises à jour ne peuvent pas renouveler les scripts auxiliaires",
        'Impossibile installare gpgv. Senza, gli aggiornamenti non possono rinnovare gli script ausiliari'),
    'Tor control available': (
        'Tor-Steuerung verfügbar', 'Control de Tor disponible',
        'Contrôle de Tor disponible', 'Controllo di Tor disponibile'),
    'No debian-tor group on this device, so mempaper cannot ask Tor for a new connection': (
        'Die Gruppe debian-tor fehlt auf diesem Gerät, daher kann mempaper bei Tor keine neue Verbindung anfordern',
        'Falta el grupo debian-tor en este dispositivo, así que mempaper no puede pedir a Tor una conexión nueva',
        'Le groupe debian-tor est absent de cet appareil, mempaper ne peut donc pas demander une nouvelle connexion à Tor',
        'Su questo dispositivo manca il gruppo debian-tor, quindi mempaper non può chiedere a Tor una nuova connessione'),
    'Could not add {user} to the debian-tor group, so mempaper cannot ask Tor for a new connection': (
        '{user} konnte nicht zur Gruppe debian-tor hinzugefügt werden, daher kann mempaper bei Tor keine neue Verbindung anfordern',
        'No se pudo añadir {user} al grupo debian-tor, así que mempaper no puede pedir a Tor una conexión nueva',
        "Impossible d'ajouter {user} au groupe debian-tor, mempaper ne peut donc pas demander une nouvelle connexion à Tor",
        'Impossibile aggiungere {user} al gruppo debian-tor, quindi mempaper non può chiedere a Tor una nuova connessione'),
    'The sudo rule for restarting Tor is not valid and was not installed': (
        'Die sudo-Regel zum Neustarten von Tor ist ungültig und wurde nicht installiert',
        'La regla de sudo para reiniciar Tor no es válida y no se instaló',
        "La règle sudo pour redémarrer Tor n'est pas valide et n'a pas été installée",
        'La regola sudo per riavviare Tor non è valida e non è stata installata'),
    'Could not restart Tor. Its new settings apply after its next restart': (
        'Tor konnte nicht neu gestartet werden. Die neuen Einstellungen gelten nach dem nächsten Neustart von Tor',
        'No se pudo reiniciar Tor. Los nuevos ajustes se aplicarán cuando se reinicie',
        "Impossible de redémarrer Tor. Ses nouveaux réglages s'appliqueront à son prochain redémarrage",
        'Impossibile riavviare Tor. Le nuove impostazioni valgono dal suo prossimo riavvio'),
    'sudo rules checked and active': (
        'sudo-Regeln geprüft und aktiv', 'Reglas de sudo comprobadas y activas',
        'Règles sudo vérifiées et actives', 'Regole sudo verificate e attive'),
    'The new sudo rules are not valid and were not installed:': (
        'Die neuen sudo-Regeln sind ungültig und wurden nicht installiert:',
        'Las nuevas reglas de sudo no son válidas y no se instalaron:',
        "Les nouvelles règles sudo ne sont pas valides et n'ont pas été installées :",
        'Le nuove regole sudo non sono valide e non sono state installate:'),
    'Could not restart polkit. Reboot the Pi to apply the new rules': (
        'polkit konnte nicht neu gestartet werden. Starte den Pi neu, damit die neuen Regeln gelten',
        'No se pudo reiniciar polkit. Reinicia la Pi para aplicar las nuevas reglas',
        'Impossible de redémarrer polkit. Redémarrez le Pi pour appliquer les nouvelles règles',
        'Impossibile riavviare polkit. Riavvia il Pi per applicare le nuove regole'),
    'mempaper can change Wi-Fi settings': (
        'mempaper kann WLAN-Einstellungen ändern', 'mempaper puede cambiar los ajustes de Wi-Fi',
        'mempaper peut modifier les réglages Wi-Fi', 'mempaper può modificare le impostazioni Wi-Fi'),
    'mempaper cannot change Wi-Fi settings yet. Reboot the Pi to apply the new rules': (
        'mempaper kann WLAN-Einstellungen noch nicht ändern. Starte den Pi neu, damit die neuen Regeln gelten',
        'mempaper todavía no puede cambiar los ajustes de Wi-Fi. Reinicia la Pi para aplicar las nuevas reglas',
        'mempaper ne peut pas encore modifier les réglages Wi-Fi. Redémarrez le Pi pour appliquer les nouvelles règles',
        'mempaper non può ancora modificare le impostazioni Wi-Fi. Riavvia il Pi per applicare le nuove regole'),
    'mempaper cannot change Wi-Fi settings, because nmcli (NetworkManager) is not installed': (
        'mempaper kann WLAN-Einstellungen nicht ändern, weil nmcli (NetworkManager) nicht installiert ist',
        'mempaper no puede cambiar los ajustes de Wi-Fi porque nmcli (NetworkManager) no está instalado',
        "mempaper ne peut pas modifier les réglages Wi-Fi, car nmcli (NetworkManager) n'est pas installé",
        'mempaper non può modificare le impostazioni Wi-Fi, perché nmcli (NetworkManager) non è installato'),
    'Installing {package} for the setup hotspot...': (
        '{package} wird für den Setup-Hotspot installiert...',
        'Instalando {package} para el punto de acceso de configuración...',
        "Installation de {package} pour le point d'accès de configuration...",
        "Installazione di {package} per l'hotspot di configurazione..."),
    'Could not install {package}, which the setup hotspot needs. Try: {command}': (
        '{package} konnte nicht installiert werden, wird aber für den Setup-Hotspot benötigt. Versuche: {command}',
        'No se pudo instalar {package}, necesario para el punto de acceso de configuración. Prueba: {command}',
        "Impossible d'installer {package}, nécessaire au point d'accès de configuration. Essayez : {command}",
        "Impossibile installare {package}, necessario per l'hotspot di configurazione. Prova: {command}"),
    "Could not turn off the system's own {service} service, which can block the setup hotspot": (
        'Der systemeigene Dienst {service} konnte nicht abgeschaltet werden und kann den Setup-Hotspot blockieren',
        'No se pudo desactivar el servicio {service} del sistema, que puede bloquear el punto de acceso de configuración',
        "Impossible de désactiver le service {service} du système, qui peut bloquer le point d'accès de configuration",
        "Impossibile disattivare il servizio {service} del sistema, che può bloccare l'hotspot di configurazione"),
    'Could not turn off the nftables service, which can block the setup hotspot': (
        'Der Dienst nftables konnte nicht abgeschaltet werden und kann den Setup-Hotspot blockieren',
        'No se pudo desactivar el servicio nftables, que puede bloquear el punto de acceso de configuración',
        "Impossible de désactiver le service nftables, qui peut bloquer le point d'accès de configuration",
        "Impossibile disattivare il servizio nftables, che può bloccare l'hotspot di configurazione"),
    'Setup hotspot services ready': (
        'Dienste für den Setup-Hotspot sind bereit',
        'Los servicios del punto de acceso de configuración están listos',
        "Les services du point d'accès de configuration sont prêts",
        "I servizi dell'hotspot di configurazione sono pronti"),
    'Could not set mempaper.service to start at boot. Before its first installation this is normal': (
        'mempaper.service konnte nicht für den automatischen Start eingerichtet werden. Vor der ersten Installation ist das normal',
        'No se pudo configurar mempaper.service para iniciarse al arrancar. Antes de la primera instalación es normal',
        "Impossible de configurer mempaper.service pour démarrer avec le système. Avant la première installation, c'est normal",
        "Impossibile impostare l'avvio automatico di mempaper.service. Prima della prima installazione è normale"),
    'Finished without the new sudo rules. Functions that need them, such as updates and the setup hotspot, may fail': (
        'Ohne die neuen sudo-Regeln beendet. Funktionen, die sie benötigen, etwa Updates und der Setup-Hotspot, können fehlschlagen',
        'Terminado sin las nuevas reglas de sudo. Pueden fallar funciones que las necesitan, como las actualizaciones y el punto de acceso de configuración',
        "Terminé sans les nouvelles règles sudo. Les fonctions qui en ont besoin, comme les mises à jour et le point d'accès de configuration, peuvent échouer",
        "Terminato senza le nuove regole sudo. Le funzioni che ne hanno bisogno, come gli aggiornamenti e l'hotspot di configurazione, potrebbero non riuscire"),

    # ── mempaper-apt-install, written by tools/install_permissions.sh ──
    'All {count} system packages mempaper needs are already installed': (
        'Alle {count} Systempakete, die mempaper benötigt, sind bereits installiert',
        'Los {count} paquetes del sistema que necesita mempaper ya están instalados',
        'Les {count} paquets système nécessaires à mempaper sont déjà installés',
        'Tutti i {count} pacchetti di sistema necessari a mempaper sono già installati'),
    'The fixed package versions are for Debian {target}. This device runs {current}, so the versions it offers are used': (
        'Die festen Paketversionen gelten für Debian {target}. Auf diesem Gerät läuft {current}, daher werden dessen Versionen verwendet',
        'Las versiones fijas de los paquetes son para Debian {target}. Este dispositivo usa {current}, así que se usan sus versiones',
        'Les versions fixes des paquets sont prévues pour Debian {target}. Cet appareil utilise {current}, ses propres versions sont donc utilisées',
        'Le versioni fisse dei pacchetti sono per Debian {target}. Questo dispositivo usa {current}, quindi si usano le sue versioni'),
    'Not at the required version: {names}': (
        'Nicht in der benötigten Version: {names}', 'No están en la versión requerida: {names}',
        'Pas à la version requise : {names}', 'Non nella versione richiesta: {names}'),
    'Not installed yet: {names}': (
        'Noch nicht installiert: {names}', 'Aún sin instalar: {names}',
        'Pas encore installés : {names}', 'Non ancora installati: {names}'),
    'Installed: {names}': (
        'Installiert: {names}', 'Instalados: {names}', 'Installés : {names}', 'Installati: {names}'),
    'Kept at the required version: {names}': (
        'Bleibt auf der benötigten Version: {names}', 'Se mantienen en la versión requerida: {names}',
        'Maintenus à la version requise : {names}', 'Mantenuti alla versione richiesta: {names}'),
    'Could not keep at the required version: {names}': (
        'Kann nicht auf der benötigten Version gehalten werden: {names}',
        'No se pudieron mantener en la versión requerida: {names}',
        'Impossible de maintenir à la version requise : {names}',
        'Impossibile mantenere alla versione richiesta: {names}'),
    'No longer kept at a fixed version: {names}': (
        'Nicht mehr auf einer festen Version gehalten: {names}', 'Ya no se mantienen en una versión fija: {names}',
        'Plus maintenus à une version fixe : {names}', 'Non più mantenuti a una versione fissa: {names}'),
    'Could not release from a fixed version: {names}': (
        'Bleibt weiterhin auf einer festen Version: {names}', 'Siguen en una versión fija: {names}',
        'Toujours maintenus à une version fixe : {names}', 'Ancora mantenuti a una versione fissa: {names}'),
    '{package} should be at version {wanted}, but {installed} is installed. It can change with upgrades': (
        '{package} sollte Version {wanted} haben, installiert ist aber {installed}. Die Version kann sich mit Updates ändern',
        '{package} debería tener la versión {wanted}, pero está instalada la {installed}. Puede cambiar con las actualizaciones',
        '{package} devrait être à la version {wanted}, mais la version {installed} est installée. Elle peut changer avec les mises à jour',
        '{package} dovrebbe avere la versione {wanted}, ma è installata la {installed}. Può cambiare con gli aggiornamenti'),
    'Available versions: {command}': (
        'Verfügbare Versionen: {command}', 'Versiones disponibles: {command}',
        'Versions disponibles : {command}', 'Versioni disponibili: {command}'),
    '{package} is no longer available, so no fixed version is used': (
        '{package} ist nicht mehr verfügbar, daher wird keine feste Version verwendet',
        '{package} ya no está disponible, así que no se usa una versión fija',
        "{package} n'est plus disponible, aucune version fixe n'est donc utilisée",
        '{package} non è più disponibile, quindi non si usa una versione fissa'),
    'Could not refresh the package list, continuing with the last one': (
        'Die Paketliste konnte nicht aktualisiert werden, es geht mit der letzten weiter',
        'No se pudo actualizar la lista de paquetes, se continúa con la última',
        "Impossible d'actualiser la liste des paquets, la dernière est utilisée",
        "Impossibile aggiornare l'elenco dei pacchetti, si continua con l'ultimo"),
    'Could not install {package} in version {version}': (
        '{package} konnte nicht in Version {version} installiert werden',
        'No se pudo instalar {package} en la versión {version}',
        "Impossible d'installer {package} en version {version}",
        'Impossibile installare {package} nella versione {version}'),
    'Could not install {package}': (
        '{package} konnte nicht installiert werden', 'No se pudo instalar {package}',
        "Impossible d'installer {package}", 'Impossibile installare {package}'),
    'Blocked by an apt hold, so they cannot be installed: {names}': (
        'Durch eine apt-Sperre (hold) blockiert und daher nicht installierbar: {names}',
        'Bloqueados por una retención de apt (hold), no se pueden instalar: {names}',
        'Bloqués par une retenue apt (hold), installation impossible : {names}',
        'Bloccati da apt (hold), quindi non installabili: {names}'),
    'To install them, run over SSH:': (
        'Zum Installieren über SSH ausführen:', 'Para instalarlos, ejecuta por SSH:',
        'Pour les installer, lancez en SSH :', 'Per installarli, esegui via SSH:'),
    'Nothing installed, because every missing package is blocked by an apt hold': (
        'Nichts installiert, weil alle fehlenden Pakete durch eine apt-Sperre (hold) blockiert sind',
        'No se instaló nada, porque todos los paquetes que faltan están bloqueados por una retención de apt (hold)',
        "Rien n'a été installé, car tous les paquets manquants sont bloqués par une retenue apt (hold)",
        'Nessuna installazione, perché tutti i pacchetti mancanti sono bloccati da apt (hold)'),
    'Installing them together failed, trying one at a time': (
        'Die gemeinsame Installation ist fehlgeschlagen, die Pakete werden einzeln versucht',
        'Falló la instalación conjunta, se prueba uno por uno',
        "L'installation groupée a échoué, essai un par un",
        "L'installazione insieme non è riuscita, si prova uno alla volta"),
    'Still not installed: {names}': (
        'Weiterhin nicht installiert: {names}', 'Siguen sin instalarse: {names}',
        'Toujours pas installés : {names}', 'Ancora non installati: {names}'),
    'Blocked by an apt hold: {names}': (
        'Durch eine apt-Sperre (hold) blockiert: {names}', 'Bloqueados por una retención de apt (hold): {names}',
        'Bloqués par une retenue apt (hold) : {names}', 'Bloccati da apt (hold): {names}'),

    # ── mempaper-apt-run and mempaper-swap, written by the same script ──
    'Repairing an interrupted package installation (dpkg --configure -a)...': (
        'Eine unterbrochene Paketinstallation wird repariert (dpkg --configure -a)...',
        'Reparando una instalación de paquetes interrumpida (dpkg --configure -a)...',
        "Réparation d'une installation de paquets interrompue (dpkg --configure -a)...",
        "Riparazione di un'installazione di pacchetti interrotta (dpkg --configure -a)..."),
    'swap on for apt': (
        'Swap für apt eingeschaltet', 'Swap activado para apt', 'Swap activé pour apt', 'Swap attivato per apt'),
    'could not switch swap on - continuing without it': (
        'Swap konnte nicht eingeschaltet werden, es geht ohne weiter', 'No se pudo activar el swap, se continúa sin él',
        "Impossible d'activer le swap, poursuite sans lui", 'Impossibile attivare lo swap, si continua senza'),
    'could not switch swap off - leaving it on': (
        'Swap konnte nicht ausgeschaltet werden und bleibt an', 'No se pudo desactivar el swap, sigue activado',
        'Impossible de désactiver le swap, il reste activé', 'Impossibile disattivare lo swap, resta attivo'),
    'swap left on: {used} MB in use, only {free} MB free to take it back': (
        'Swap bleibt an: {used} MB belegt, aber nur {free} MB Arbeitsspeicher frei',
        'El swap sigue activado: {used} MB en uso y solo {free} MB de memoria libre',
        'Le swap reste activé : {used} Mo utilisés, mais seulement {free} Mo de mémoire libre',
        'Lo swap resta attivo: {used} MB in uso, ma solo {free} MB di memoria libera'),
    'swap already on (holders: {names})': (
        'Swap ist bereits an (genutzt von: {names})', 'El swap ya está activado (lo usan: {names})',
        'Le swap est déjà activé (utilisé par : {names})', 'Lo swap è già attivo (usato da: {names})'),
    'swap still held by: {names}': (
        'Swap wird noch gebraucht von: {names}', 'El swap aún lo necesitan: {names}',
        'Le swap est encore nécessaire à : {names}', 'Lo swap serve ancora a: {names}'),
    'no swap file at {path} - nothing to switch on': (
        'Keine Swap-Datei unter {path}, es gibt nichts einzuschalten', 'No hay archivo de swap en {path}, no hay nada que activar',
        "Aucun fichier de swap à {path}, rien à activer", 'Nessun file di swap in {path}, niente da attivare'),
    'dpkg --configure -a did not complete; continuing with {step}': (
        'dpkg --configure -a wurde nicht abgeschlossen, es geht mit {step} weiter',
        'dpkg --configure -a no terminó, se continúa con {step}',
        "dpkg --configure -a n'a pas abouti, poursuite avec {step}",
        'dpkg --configure -a non è terminato, si continua con {step}'),
    'swap off': ('Swap ausgeschaltet', 'Swap desactivado', 'Swap désactivé', 'Swap disattivato'),

    # ── tools/postinstall.sh ──
    '/ is read-only and could not be made writable, so steps that write to /etc are skipped': (
        '/ ist schreibgeschützt und konnte nicht beschreibbar gemacht werden, daher werden Schritte übersprungen, die nach /etc schreiben',
        '/ es de solo lectura y no se pudo hacer escribible, así que se omiten los pasos que escriben en /etc',
        "/ est en lecture seule et n'a pas pu être rendu accessible en écriture, les étapes qui écrivent dans /etc sont donc ignorées",
        '/ è in sola lettura e non è stato possibile renderlo scrivibile, quindi i passaggi che scrivono in /etc vengono saltati'),
    'Periodic TRIM': ('Regelmäßiges TRIM', 'TRIM periódico', 'TRIM périodique', 'TRIM periodico'),
    'TRIM works and already runs every week': (
        'TRIM funktioniert und läuft bereits jede Woche', 'TRIM funciona y ya se ejecuta cada semana',
        "TRIM fonctionne et s'exécute déjà chaque semaine", 'TRIM funziona ed è già eseguito ogni settimana'),
    'TRIM works and now runs every week': (
        'TRIM funktioniert und läuft ab jetzt jede Woche', 'TRIM funciona y a partir de ahora se ejecuta cada semana',
        "TRIM fonctionne et s'exécute désormais chaque semaine", 'TRIM funziona e da ora viene eseguito ogni settimana'),
    'TRIM works but could not be scheduled. Run it now and then: {command}': (
        'TRIM funktioniert, konnte aber nicht eingeplant werden. Führe es ab und zu aus: {command}',
        'TRIM funciona, pero no se pudo programar. Ejecútalo de vez en cuando: {command}',
        "TRIM fonctionne mais n'a pas pu être planifié. Lancez-le de temps en temps : {command}",
        'TRIM funziona, ma non è stato possibile programmarlo. Eseguilo ogni tanto: {command}'),
    'This card does not support TRIM, so deleted data can stay on it': (
        'Diese Karte unterstützt kein TRIM, gelöschte Daten können daher darauf erhalten bleiben',
        'Esta tarjeta no admite TRIM, por lo que los datos borrados pueden permanecer en ella',
        'Cette carte ne prend pas en charge TRIM, des données supprimées peuvent donc y rester',
        'Questa scheda non supporta TRIM, quindi i dati cancellati possono restarvi'),
    'If it ever held wallet data in clear text, only re-flashing erases it': (
        'Falls darauf jemals Wallet-Daten im Klartext lagen, löscht sie nur ein erneutes Flashen',
        'Si alguna vez guardó datos de la cartera en texto claro, solo volver a grabarla los borra',
        'Si elle a déjà contenu des données de portefeuille en clair, seul un reflashage les efface',
        'Se ha mai contenuto dati del wallet in chiaro, solo riscriverla li cancella'),
    'Swap for source builds': (
        'Swap für das Bauen von Paketen', 'Swap para compilar paquetes',
        'Swap pour la compilation de paquets', 'Swap per compilare pacchetti'),
    'setup_swap.sh is missing, swap is not set up': (
        'setup_swap.sh fehlt, Swap wird nicht eingerichtet', 'Falta setup_swap.sh, no se configura el swap',
        "setup_swap.sh est absent, le swap n'est pas configuré", 'Manca setup_swap.sh, lo swap non viene configurato'),
    'Swap file not needed ({memory} MB RAM)': (
        'Keine Swap-Datei nötig ({memory} MB RAM)', 'No hace falta archivo de swap ({memory} MB de RAM)',
        "Fichier de swap inutile ({memory} Mo de RAM)", 'File di swap non necessario ({memory} MB di RAM)'),
    'Swap file already present: {path}': (
        'Swap-Datei bereits vorhanden: {path}', 'El archivo de swap ya existe: {path}',
        'Fichier de swap déjà présent : {path}', 'File di swap già presente: {path}'),
    'Disk-backed swap already active — leaving it as it is': (
        'Swap auf der Karte ist bereits aktiv und bleibt unverändert', 'Ya hay swap en disco activo, se deja como está',
        'Un swap sur disque est déjà actif, il reste inchangé', 'Lo swap su disco è già attivo, resta invariato'),
    'Only {free} MB free on / — skipping the {size} MB swap file': (
        'Nur {free} MB auf / frei, die Swap-Datei mit {size} MB wird nicht angelegt',
        'Solo {free} MB libres en /, no se crea el archivo de swap de {size} MB',
        "Seulement {free} Mo libres sur /, le fichier de swap de {size} Mo n'est pas créé",
        'Solo {free} MB liberi su /, il file di swap da {size} MB non viene creato'),
    'Swap file created for source builds': (
        'Swap-Datei für das Bauen von Paketen angelegt', 'Archivo de swap creado para compilar paquetes',
        'Fichier de swap créé pour la compilation de paquets', 'File di swap creato per compilare pacchetti'),
    'Swap is already set up correctly': (
        'Swap ist bereits richtig eingerichtet', 'El swap ya está bien configurado',
        'Le swap est déjà correctement configuré', 'Lo swap è già configurato correttamente'),
    'Swap file could not be set up, building packages may run out of memory': (
        'Die Swap-Datei konnte nicht eingerichtet werden, beim Bauen von Paketen kann der Speicher ausgehen',
        'No se pudo configurar el archivo de swap, al compilar paquetes puede faltar memoria',
        "Le fichier de swap n'a pas pu être configuré, la compilation de paquets peut manquer de mémoire",
        'Impossibile configurare il file di swap, la compilazione di pacchetti può esaurire la memoria'),
    'Swap turned off, it is turned on when it is needed': (
        'Swap ausgeschaltet, es wird bei Bedarf eingeschaltet', 'Swap desactivado, se activa cuando hace falta',
        'Swap désactivé, il est activé en cas de besoin', 'Swap disattivato, viene attivato quando serve'),
    'Swap only under pressure': (
        'Swap nur bei knappem Speicher', 'Swap solo con poca memoria',
        'Swap seulement si la mémoire manque', 'Swap solo con poca memoria'),
    'Swap is only used when memory runs out': (
        'Swap wird nur genutzt, wenn der Speicher knapp wird', 'El swap solo se usa cuando falta memoria',
        "Le swap n'est utilisé que lorsque la mémoire manque", 'Lo swap si usa solo quando manca memoria'),
    'Swap is only used when memory runs out, starting with the next boot': (
        'Swap wird ab dem nächsten Systemstart nur genutzt, wenn der Speicher knapp wird',
        'A partir del próximo arranque, el swap solo se usa cuando falta memoria',
        "À partir du prochain démarrage, le swap n'est utilisé que lorsque la mémoire manque",
        'Dal prossimo avvio lo swap si usa solo quando manca memoria'),
    'Could not write {path}, so the system default decides when swap is used': (
        '{path} konnte nicht geschrieben werden, daher gilt für Swap die Standardeinstellung des Systems',
        'No se pudo escribir {path}, así que el uso del swap sigue el ajuste predeterminado del sistema',
        "Impossible d'écrire {path}, l'utilisation du swap suit donc le réglage par défaut du système",
        "Impossibile scrivere {path}, quindi l'uso dello swap segue l'impostazione predefinita del sistema"),
    'System settings checked': (
        'Systemeinstellungen geprüft', 'Ajustes del sistema comprobados',
        'Réglages système vérifiés', 'Impostazioni di sistema verificate'),
}

_REST = {'names', 'reason', 'command'}

# A leading status symbol, which stays as it is.
_MARKER = re.compile(r'(\s*(?:[▶✅⚠❌📌🔓📦ℹ]\ufe0f?\s*)?)(.*)', re.DOTALL)


def _pattern(text):
    """A template as a regular expression with a named group per value."""
    parts = re.split(r'\{(\w+)\}', text)
    return re.compile(''.join(
        f'(?P<{part}>{".+" if part in _REST else r"[^ ]+"})' if i % 2 else re.escape(part)
        for i, part in enumerate(parts)))


_PATTERNS = [(_pattern(text), text) for text in _MESSAGES if '{' in text]


def translate_script_line(line, language):
    """A script's line in `language`, or unchanged if it has no translation."""
    if language not in _LANGUAGES:
        return line
    index = _LANGUAGES.index(language)
    marker, text = _MARKER.fullmatch(line).groups()
    if text in _MESSAGES:
        return marker + _MESSAGES[text][index]
    for pattern, key in _PATTERNS:
        if match := pattern.fullmatch(text):
            return marker + _MESSAGES[key][index].format(**match.groupdict())
    return line
