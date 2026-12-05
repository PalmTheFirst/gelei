app_id = 'nl.gelei.Gelei'

desktop_file = files(app_id + '.desktop')
install_data(desktop_file, install_dir: get_option('datadir') / 'applications')

desktop_validate = find_program('desktop-file-validate', required: false)
if desktop_validate.found()
  test('Validate desktop file', desktop_validate, args: [desktop_file])
endif

metainfo_file = files(app_id + '.metainfo.xml')
install_data(metainfo_file, install_dir: get_option('datadir') / 'metainfo')

appstreamcli = find_program('appstreamcli', required: false)
if appstreamcli.found()
  test('Validate metainfo file', appstreamcli, args: ['validate', '--no-net', '--explain',
    # Nog geen homepage; verwijder deze override zodra er een is.
    '--override=url-homepage-missing=info', metainfo_file])
endif

install_data(
  'icons/hicolor/scalable/apps/' + app_id + '.svg',
  install_dir: get_option('datadir') / 'icons/hicolor/scalable/apps',
)
