{ lib, python3Packages }:

python3Packages.buildPythonApplication {
  pname = "hilink-inbox";
  version = "0.1.0";
  pyproject = true;

  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../pyproject.toml
      (lib.fileset.fileFilter (f: f.hasExt "py" || f.hasExt "html" || f.hasExt "css" || f.hasExt "js") ../src)
      (lib.fileset.fileFilter (f: f.hasExt "py") ../tests)
    ];
  };

  build-system = [ python3Packages.setuptools ];
  dependencies = with python3Packages; [
    fastapi
    httpx
    huawei-lte-api
    itsdangerous
    jinja2
    python-multipart
    uvicorn
  ];
  nativeCheckInputs = [ python3Packages.pytestCheckHook ];

  meta = {
    description = "Keep a Huawei HiLink modem's SMS, as conversations on a web page and in Telegram";
    mainProgram = "hilink-inbox";
  };
}
