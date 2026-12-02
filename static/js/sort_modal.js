// Mini modal de ordenamiento (compartido por Mis Libros y Mi TV).
// Al elegir una opción se recarga la página con ?orden=..., conservando
// el resto de parámetros (q, tipo).
document.addEventListener('DOMContentLoaded', function () {
    const sortBtn = document.getElementById('sortBtn');
    const sortModal = document.getElementById('sortModal');
    if (!sortBtn || !sortModal) {
        return;
    }

    const currentOrden = new URLSearchParams(window.location.search).get('orden') || 'fecha_desc';

    sortModal.querySelectorAll('.sort-option').forEach(function (option) {
        if (option.dataset.orden === currentOrden) {
            option.classList.add('active');
        }
        option.addEventListener('click', function () {
            const params = new URLSearchParams(window.location.search);
            params.set('orden', option.dataset.orden);
            params.delete('page');
            window.location.search = params.toString();
        });
    });

    const closeSortModal = () => {
        if (sortModal.style.display !== 'none') {
            sortModal.style.display = 'none';
            sortBtn.focus();
        }
    };

    sortBtn.addEventListener('click', function () {
        if (sortModal._closeTimer) {
            clearTimeout(sortModal._closeTimer);
            sortModal._closeTimer = null;
        }
        sortModal.classList.remove('modal-closing');
        sortModal.style.display = 'flex';
        const activeOption = sortModal.querySelector('.sort-option.active, .sort-option');
        activeOption?.focus();
    });

    const closeBtn = sortModal.querySelector('.sort-close');
    if (closeBtn) {
        closeBtn.addEventListener('click', closeSortModal);
    }

    document.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' && sortModal.style.display === 'flex') {
            closeSortModal();
        }
    });
});
